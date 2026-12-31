"""일련번호 기반 물리 디렉터리 격리 및 레이블 인식 테마 매니저.

지식 관리자가 테마의 레이블이나 설명을 언제든지 자유롭게 수정하더라도 물리적 SQLite 파일이나 디렉터리가 영향받지 않도록, 디렉터리 경로는 순수 일련번호(0, 1, 2...)로 영구 고정 관리하고 이용자 및 시스템에는 레이블(Label)로 인식되도록 합니다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

from ..core import ids
from ..core.config import ROOT, Settings, get_settings
from ..ontology.base import normalize_name
from . import db as dbm
from . import permalinks
from . import themes as _themes_store

log = logging.getLogger("claire.theme")

# Retired by claire.db version 27. Only ``_retire_legacy_registry`` reads it, once.
LEGACY_REGISTRY_FILENAME = "themes.json"

# The DB files (resolved paths) that this process prepared with a writable reload: ``init_db``, the legacy imports, the default row, and the number backfill. Each step is idempotent, and ``dbm.connect_existing`` expects them once at process start. A later reload of a prepared file only reads the rows; a route that calls ``get_kb`` for each row of a list thus does not run the migrations for each row.
_prepared_db_files: set[str] = set()
_prepare_lock = threading.Lock()

# O5: 테마 FQDN 쓰기는 폐지됐다. 옛 테마 호스트의 308 리다이렉트(``legacy_hosts``)도 v75에서 없앴다.
THEME_FQDN_RETIRED_MESSAGE = "theme FQDN is retired"

_DNS_NAME_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z",
    re.IGNORECASE,
)
_GA_ID_RE = re.compile(r"^(?:G|GTM)-[A-Z0-9]{4,20}$")


def validate_fqdn(candidate: str | None) -> str:
    """FQDN 문자열 정규화 및 RFC 1123 DNS 호스트명 검증.

    - 앞뒤 공백 제거 및 소문자 변환
    - http://, https:// 등의 스킴이나 경로(/...), 포트(:...)는 허용하지 않음
    - 유효하지 않은 경우 ValueError 발생
    - 빈 문자열 또는 None은 FQDN 미지정을 의미하며 빈 문자열("") 반환
    """
    if candidate is None:
        return ""
    cleaned = str(candidate).strip().lower()
    if not cleaned:
        return ""
    if "/" in cleaned or "\\" in cleaned or ":" in cleaned or " " in cleaned or "@" in cleaned:
        raise ValueError(f"유효하지 않은 FQDN 형식입니다: {candidate!r} (스킴, 포트, 경로는 포함할 수 없습니다)")
    if cleaned.endswith("."):
        raise ValueError("FQDN 끝에 마침표(.)를 포함할 수 없습니다.")
    if "." not in cleaned:
        raise ValueError(f"FQDN은 도메인과 TLD를 구분하는 마침표(.)를 포함해야 합니다: {candidate!r}")
    if not _DNS_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"유효하지 않은 DNS 호스트명(FQDN)입니다: {candidate!r}")
    return cleaned


def validate_ga_measurement_id(candidate: str | None) -> str:
    """Google Analytics 4 측정 ID (예: G-XXXXXXXXXX, GTM-XXXXXXX) 정규화 및 검증."""
    if candidate is None:
        return ""
    cleaned = str(candidate).strip()
    if not cleaned:
        return ""
    if not _GA_ID_RE.fullmatch(cleaned):
        raise ValueError(f"유효하지 않은 Google Analytics 측정 ID 형식입니다: {candidate!r}")
    return cleaned


class KnowledgeBaseNotFound(KeyError):
    """테마를 찾지 못했거나 접근할 수 없다.

    비공개 테마의 존재를 드러내지 않도록 두 경우의 메시지를 구분하지 않는다. 기존 `except KeyError` 처리와 호환되도록 KeyError를 상속한다.
    """

    def __init__(self, theme_ref: Any) -> None:
        self.theme_ref = theme_ref
        super().__init__(f"테마를 찾을 수 없습니다: {theme_ref}")

    def __str__(self) -> str:
        return str(self.args[0])


# A personal knowledge base has no name of its own: its name is interface text in the active locale (owner decision 2026-12-04). The stored ``knowledge_bases.label`` of a personal knowledge base is empty.
PERSONAL_KB_LABEL_KEY = "kb.personal.label"
# The description of a personal knowledge base is interface text too, and it does not change (owner decision 2026-12-05).
PERSONAL_KB_DESCRIPTION_KEY = "kb.personal.description"


def personal_kb_label() -> str:
    """The name of each personal knowledge base: the catalog text of ``PERSONAL_KB_LABEL_KEY`` in the active locale."""
    from ..i18n import t

    return t(PERSONAL_KB_LABEL_KEY)


def personal_kb_description() -> str:
    """The description of each personal knowledge base: the catalog text of ``PERSONAL_KB_DESCRIPTION_KEY`` in the active locale."""
    from ..i18n import t

    return t(PERSONAL_KB_DESCRIPTION_KEY)


def kb_label(label: str, *, is_personal: bool) -> str:
    """The name to show for a knowledge base row: the interface text for a personal knowledge base, else the stored label."""
    return personal_kb_label() if is_personal else label


@dataclass
class KnowledgeBaseInfo:
    id: int
    seq: int
    # The stored label. For a personal knowledge base, reading ``label`` gives ``personal_kb_label()`` (see ``__getattribute__``).
    label: str
    description: str = ""
    db_path: str = ""
    is_personal: bool = False
    is_public: bool = True
    fqdn: str = ""
    ga_measurement_id: str = ""
    presentation_enabled: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0
    # 소유 계정(§13.1). v15 이전 항목과 기본값은 관리자(1)다. 새로 쓰는 themes.json 항목에는 항상 들어간다.
    # P1 싱글 모드에서는 관리자(1)다. P3 L3-e에서 명시 인자로 바꾼다.
    # None for a shared knowledge base: it has no owner (CT2).
    account_id: int | None = dbm.ADMIN_ACCOUNT_ID
    # v28 (shared knowledge bases, design Section 11.2). ``knowledge_type`` is None for a personal knowledge base (CT18).
    created_by_account_id: int | None = None
    knowledge_type: str | None = None
    join_policy: str = "approval"
    state: str = "active"
    archived_at: float | None = None
    # Seed entities (bilateral auto-contribution): canonical dicts {"type", "name", "norm_name", "aliases"}, at most MAX_SEED_ENTITIES.
    seed_entities: tuple[dict[str, Any], ...] = ()
    # v16(§13.2). 외부 번호(항상 >= 2^56, §7.2). 내부 ``id``는 내부 키로 남는다(K9).
    number: int | None = None
    # 공개 상태 변경·문서 purge 때 올린다. 열람 capability URL을 즉시 무효화한다(§5.2).
    visibility_epoch: int = 1
    # 테마 고정 임베딩 공간(§10.4). 빈 값이면 아직 정하지 않음.
    embed_provider: str = ""
    embed_model: str = ""
    active_space_id: str | None = None
    target_space_id: str | None = None
    effective_knowledge_type: str | None = None
    worldview_updated_at: float | None = None
    # v100 (Case collaboration & Scribe Federation).
    scribe_federation_state: str = "disabled"
    scribe_note_visibility: str | None = None
    scribe_federation_scope: str = "local_only"
    scribe_terminated_at: float | None = None
    scribe_terminated_by_account_id: int | None = None

    def __getattribute__(self, name: str) -> Any:
        if name in ("label", "description") and object.__getattribute__(self, "is_personal"):
            return personal_kb_label() if name == "label" else personal_kb_description()
        return object.__getattribute__(self, name)

    @property
    def stored_label(self) -> str:
        """The value of the column ``knowledge_bases.label``: empty for a personal knowledge base."""
        return "" if self.is_personal else object.__getattribute__(self, "label")

    @property
    def stored_description(self) -> str:
        """The value of the column ``knowledge_bases.description``: empty for a personal knowledge base."""
        return "" if self.is_personal else object.__getattribute__(self, "description")

    @property
    def is_shared(self) -> bool:
        """A shared knowledge base: not personal and without an owner (design Section 11.2)."""
        return not self.is_personal and self.account_id is None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        # O4·§7.1 c: 번호는 JS 정밀도를 넘으므로 JSON에서는 항상 10진 문자열이다.
        d["number"] = ids.format_public_id(self.number) if self.number is not None else None
        return d

    @classmethod
    def from_legacy_registry_entry(cls, data: dict[str, Any]) -> KnowledgeBaseInfo:
        """An entry of the retired ``themes.json``. The file has the names before version 27 (``is_default``)."""
        is_def = bool(data.get("is_default", False))
        tid = int(data.get("id", 0))
        return cls(
            id=tid,
            seq=int(data.get("seq", data.get("id", 0))),
            label=str(data.get("label", "")),
            description=str(data.get("description", "")),
            db_path=str(data.get("db_path", "")),
            is_personal=is_def,
            is_public=bool(data.get("is_public", data.get("public", True))),
            fqdn=validate_fqdn(data.get("fqdn")),
            ga_measurement_id=validate_ga_measurement_id(
                data.get("ga_measurement_id", data.get("ga_id"))
            ),
            presentation_enabled=bool(
                data.get("presentation_enabled", data.get("is_presentation_enabled", False))
            ),
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            # themes.json 항목에 account_id가 없으면 v15 이전의 관리자 테마다(§13.1).
            account_id=_owner_account_id(data, "themes.json"),
            number=_theme_number(data.get("number"), "themes.json", data.get("id")),
            visibility_epoch=_visibility_epoch(data.get("visibility_epoch"), "themes.json", data.get("id")),
            embed_provider=str(data.get("embed_provider") or "").strip(),
            embed_model=str(data.get("embed_model") or "").strip(),
        )


def embed_mismatch(theme: KnowledgeBaseInfo, embed_provider: str | None, embed_model: str | None) -> bool:
    """현재 임베딩 설정이 테마의 고정 임베딩 공간과 다른가(§10.4). 화면의 re-embed 필요 표시용.

    아직 고정되지 않은 테마는 첫 저장이 고정하므로 False다. 모델이 다르면 True. 프로바이더는 양쪽 모두 알려져 있고 다를 때만 True다.
    프로바이더 이름은 ``store.vectors.resolve_embed_identity``가 돌려주는 임베딩 백엔드 이름으로 넘긴다.
    ``theme``은 DB에서 다시 읽은 값이어야 한다. 고정은 첫 임베딩 저장 때 DB에서 일어나므로 캐시된 ``KnowledgeBaseInfo``는 늦을 수 있다.
    """
    from .vectors import canonical_provider_slug

    pinned_model = (theme.embed_model or "").strip()
    if not pinned_model:
        return False
    if (embed_model or "").strip() != pinned_model:
        return True
    pinned_provider = (theme.embed_provider or "").strip()
    current_provider = (embed_provider or "").strip()
    if not (pinned_provider and current_provider):
        return False
    return canonical_provider_slug(pinned_provider) != canonical_provider_slug(current_provider)


def _theme_number(raw: Any, source: str, kb_id: Any) -> int | None:
    """번호는 10진 문자열·정수 모두 받는다(O4). 없으면 None(v16 이관 전). 형식이 틀리면 추측하지 않고 실패한다(C1)."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        return ids.parse_public_id(raw.strip() if isinstance(raw, str) else raw)
    except ValueError as exc:
        raise ValueError(f"{source}: theme {kb_id!r} has invalid number {raw!r}") from exc


def _visibility_epoch(raw: Any, source: str, kb_id: Any) -> int:
    if raw is None:
        return 1
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(f"{source}: theme {kb_id!r} has invalid visibility_epoch {raw!r}")
    return raw


def _owner_account_id(data: dict[str, Any], source: str, *, allow_none: bool = False) -> int | None:
    """``account_id``가 없는 항목은 v15 이전 관리자 것(1)이다. 값이 비정수면 추측하지 않고 실패한다(C1). NULL은 공유 지식 베이스의 행에서만 받는다(``allow_none``)."""
    if "account_id" not in data:
        return dbm.ADMIN_ACCOUNT_ID
    raw = data["account_id"]
    if raw is None and allow_none:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"{source}: theme {data.get('id')!r} has invalid account_id {raw!r}")
    return raw


JOIN_POLICIES = ("open", "approval")
KB_STATES = ("active", "archived")
SCRIBE_FEDERATION_STATES = ("disabled", "active", "terminated")
SCRIBE_NOTE_VISIBILITIES = ("public", "unlisted", "followers", "kb")
SCRIBE_FEDERATION_SCOPES = ("local_only", "external_allowed")
CONTRIBUTOR_ROLES = ("member", "collaborator")
MAX_SEED_ENTITIES = 20
MAX_SEED_ENTITY_LENGTH = 200


class BulkContributorError(ValueError):
    """Explicit failure when resolving contributor accounts or source shared KBs."""

    def __init__(self, status: int, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_accounts(conn: sqlite3.Connection, query: str = "", *, limit: int = 20) -> list[dict[str, Any]]:
    """Search active accounts for Shared KB contributor selection.

    Substring matches apply only to ``profile_public = 1`` accounts; private-profile accounts match only by exact case-insensitive ``username``. Never returns emails, credentials, or non-active accounts.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer between 1 and 50")
    cleaned = str(query or "").strip()
    if not cleaned:
        rows = conn.execute(
            "SELECT id, public_id, username, display_name, profile_public "
            "FROM accounts WHERE status='active' AND username IS NOT NULL AND profile_public=1 "
            "ORDER BY lower(username), id LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        lowered = cleaned.lower()
        like_pat = f"%{_escape_like(lowered)}%"
        ascii_exact = lowered if cleaned.isascii() else ""
        if ascii_exact:
            rows = conn.execute(
                "SELECT id, public_id, username, display_name, profile_public "
                "FROM accounts "
                "WHERE status='active' AND username IS NOT NULL AND ("
                "  (profile_public=1 AND (lower(username) LIKE ? ESCAPE '\\' OR lower(display_name) LIKE ? ESCAPE '\\' OR CAST(public_id AS TEXT)=?))"
                "  OR (profile_public=0 AND lower(username)=?)"
                ") "
                "ORDER BY CASE WHEN lower(username)=? THEN 0 ELSE 1 END, lower(username), id LIMIT ?",
                (like_pat, like_pat, cleaned, ascii_exact, ascii_exact, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, public_id, username, display_name, profile_public "
                "FROM accounts "
                "WHERE status='active' AND username IS NOT NULL AND profile_public=1 AND lower(display_name) LIKE ? ESCAPE '\\' "
                "ORDER BY lower(username), id LIMIT ?",
                (like_pat, limit),
            ).fetchall()
    return [
        {
            "account_id": int(r["id"]),
            "account": ids.format_public_id(int(r["public_id"])),
            "display_name": str(r["display_name"] or ""),
            "username": None if r["username"] is None else str(r["username"]),
            "profile_public": bool(r["profile_public"]),
        }
        for r in rows
    ]


def _resolve_single_account_ref(conn: sqlite3.Connection, ref: str | int) -> int:
    """Resolve one active account by 18-digit ``public_id`` or exact case-insensitive ``username``."""
    if isinstance(ref, bool):
        raise BulkContributorError(400, "contributor_account_invalid", "Invalid contributor account reference")
    text = str(ref).strip()
    if not text:
        raise BulkContributorError(400, "contributor_account_invalid", "Empty contributor account reference")
    row = None
    if text.isascii() and text.isdigit():
        try:
            pub_id = ids.parse_public_id(text)
        except ValueError as exc:
            raise BulkContributorError(400, "contributor_account_invalid", f"Invalid account number: {text!r}") from exc
        row = conn.execute("SELECT id, status FROM accounts WHERE public_id=?", (pub_id,)).fetchone()
    else:
        if not text.isascii():
            raise BulkContributorError(400, "contributor_account_invalid", f"Invalid account username: {text!r}")
        row = conn.execute("SELECT id, status FROM accounts WHERE lower(username)=?", (text.lower(),)).fetchone()
    if row is None or str(row["status"]) != "active":
        raise BulkContributorError(404, "contributor_account_not_found", f"Active contributor account not found: {text!r}")
    return int(row["id"])


def resolve_bulk_contributor_ids(
    conn: sqlite3.Connection,
    *,
    founder_account_id: int | None = None,
    contributor_accounts: Sequence[str | int] | None = None,
    copy_members_from_kbs: Sequence[str | int] | None = None,
) -> list[int]:
    """Validate and deduplicate active contributor account IDs from explicit accounts and source Shared KBs.

    - Validates every explicit account reference (must exist and be ``active``).
    - Validates every source Shared KB reference (must be an 18-digit Shared KB number; rejects personal or missing KBs).
    - Copies only ``state='active'`` memberships belonging to ``status='active'`` accounts.
    - Excludes ``founder_account_id`` so the founder retains ``moderator`` protection (CT8).
    """
    ordered: list[int] = []
    seen: set[int] = set()

    def _add(aid: int) -> None:
        if founder_account_id is not None and aid == int(founder_account_id):
            return
        if aid not in seen:
            seen.add(aid)
            ordered.append(aid)

    for ref in contributor_accounts or ():
        _add(_resolve_single_account_ref(conn, ref))

    for kb_ref in copy_members_from_kbs or ():
        if isinstance(kb_ref, bool):
            raise BulkContributorError(400, "source_kb_invalid", "Invalid source KB number")
        text = str(kb_ref).strip()
        if not text or not text.isascii() or not text.isdigit():
            raise BulkContributorError(400, "source_kb_invalid", f"Invalid source KB number: {kb_ref!r}")
        try:
            kb_number = ids.parse_public_id(text)
        except ValueError as exc:
            raise BulkContributorError(400, "source_kb_invalid", f"Invalid source KB number: {kb_ref!r}") from exc
        kb_row = conn.execute(
            "SELECT id, is_personal, account_id FROM knowledge_bases WHERE number=?",
            (kb_number,),
        ).fetchone()
        if kb_row is None or int(kb_row["is_personal"] or 0) == 1 or kb_row["account_id"] is not None:
            raise BulkContributorError(404, "source_kb_not_found", f"Shared knowledge base not found: {text}")
        member_rows = conn.execute(
            "SELECT m.account_id FROM kb_memberships m "
            "JOIN accounts a ON a.id = m.account_id "
            "WHERE m.kb_id=? AND m.state='active' AND a.status='active' "
            "ORDER BY m.requested_at, m.account_id",
            (int(kb_row["id"]),),
        ).fetchall()
        for mr in member_rows:
            _add(int(mr["account_id"]))

    return ordered


def _clean_seed_aliases(raw_aliases: Any, *, canonical_norm: str) -> list[str]:
    if raw_aliases is None:
        return []
    if not isinstance(raw_aliases, (list, tuple)):
        raise ValueError("seed_entities_invalid")
    aliases: list[str] = []
    seen_norms: set[str] = {canonical_norm}
    for raw in raw_aliases:
        if not isinstance(raw, str):
            raise ValueError("seed_entities_invalid")
        cleaned = raw.strip()
        if not cleaned or len(cleaned) > MAX_SEED_ENTITY_LENGTH:
            continue
        anorm = normalize_name(cleaned)
        if not anorm or anorm in seen_norms:
            continue
        seen_norms.add(anorm)
        aliases.append(cleaned)
    return aliases


def validate_seed_entities(value: Any) -> tuple[dict[str, Any], ...]:
    """Validate structured seed entities: list of ``{"type", "name", ...}`` dicts, at most 20, deduplicated by ``(type, norm_name)``."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("seed_entities_invalid")
    seeds: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("seed_entities_invalid")
        raw_type = item.get("type")
        raw_name = item.get("name")
        if not isinstance(raw_type, str) or not isinstance(raw_name, str):
            raise ValueError("seed_entities_invalid")
        etype = raw_type.strip()
        name = raw_name.strip()
        if not etype or len(etype) > MAX_SEED_ENTITY_LENGTH or not name or len(name) > MAX_SEED_ENTITY_LENGTH:
            raise ValueError("seed_entities_invalid")
        norm = normalize_name(name)
        if not norm:
            raise ValueError("seed_entities_invalid")
        if "norm_name" in item and item["norm_name"] is not None:
            if not isinstance(item["norm_name"], str) or not normalize_name(item["norm_name"]):
                raise ValueError("seed_entities_invalid")
        aliases = _clean_seed_aliases(item.get("aliases"), canonical_norm=norm)
        key = (etype, norm)
        if key not in seen_keys:
            seen_keys.add(key)
            seeds.append({"type": etype, "name": name, "norm_name": norm, "aliases": aliases})
    if len(seeds) > MAX_SEED_ENTITIES:
        raise ValueError("seed_entities_too_many")
    return tuple(seeds)


def allowed_seed_kb_ids(
    conn: sqlite3.Connection,
    *,
    account_id: int | None,
    target_kb_id: int | None = None,
    personal_only: bool = False,
) -> list[int]:
    """Return allowed KB IDs (in priority order) for resolving seed entities from DB."""
    kb_ids: list[int] = []
    if not personal_only and target_kb_id is not None:
        kb_ids.append(int(target_kb_id))
    if account_id is not None:
        row = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=?", (int(account_id),)).fetchone()
        if row is not None and int(row[0]) not in kb_ids:
            kb_ids.append(int(row[0]))
    if personal_only:
        return kb_ids
    for row in conn.execute("SELECT id FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL AND is_public=1 AND state='active' ORDER BY id").fetchall():
        kid = int(row[0])
        if kid not in kb_ids:
            kb_ids.append(kid)
    return kb_ids


def resolve_seed_entities(conn: sqlite3.Connection, value: Any, *, allowed_kb_ids: Sequence[int]) -> tuple[dict[str, Any], ...]:
    """Validate seed entity inputs and resolve canonical ``{"type", "name", "norm_name", "aliases"}`` strictly from the allowed DB entity pool."""
    validated = validate_seed_entities(value)
    if not validated:
        return ()
    pool = list(dict.fromkeys(int(k) for k in allowed_kb_ids))
    if not pool:
        raise ValueError("seed_entity_not_found")
    priority = {kb_id: idx for idx, kb_id in enumerate(pool)}
    marks = ", ".join("?" for _ in pool)
    resolved: list[dict[str, Any]] = []
    for seed in validated:
        rows = conn.execute(
            f"SELECT kb_id, type, name, norm_name, aliases FROM entities WHERE kb_id IN ({marks}) AND type=? AND norm_name=?",
            (*pool, seed["type"], seed["norm_name"]),
        ).fetchall()
        if not rows:
            raise ValueError("seed_entity_not_found")
        rows.sort(key=lambda r: (priority[int(r["kb_id"])], str(r["name"])))
        primary = rows[0]
        canonical_type = str(primary["type"]).strip()
        canonical_name = str(primary["name"]).strip()
        canonical_norm = str(primary["norm_name"]).strip() or seed["norm_name"]
        merged_aliases: list[str] = []
        seen_norms: set[str] = {canonical_norm}
        for row in rows:
            try:
                raw_list = json.loads(row["aliases"] or "[]")
            except (TypeError, ValueError):
                raw_list = []
            if not isinstance(raw_list, list):
                continue
            for raw_alias in raw_list:
                if not isinstance(raw_alias, str):
                    continue
                cleaned = raw_alias.strip()
                anorm = normalize_name(cleaned)
                if cleaned and len(cleaned) <= MAX_SEED_ENTITY_LENGTH and anorm and anorm not in seen_norms:
                    seen_norms.add(anorm)
                    merged_aliases.append(cleaned)
        resolved.append({"type": canonical_type, "name": canonical_name, "norm_name": canonical_norm, "aliases": merged_aliases})
    return tuple(resolved)


def _stored_seed_entities(raw: Any) -> tuple[dict[str, Any], ...]:
    """Read stored structured seed entities from JSON; ignore legacy bare strings cleanly."""
    if raw in (None, "", "[]"):
        return ()
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        log.warning("knowledge_bases.seed_entities has invalid JSON; it reads as empty")
        return ()
    if not isinstance(parsed, list):
        log.warning("knowledge_bases.seed_entities has a value that is not a list; it reads as empty")
        return ()
    dict_items = [item for item in parsed if isinstance(item, Mapping)]
    if not dict_items:
        return ()
    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for item in dict_items:
        try:
            validated = validate_seed_entities([item])
        except ValueError:
            continue
        if not validated:
            continue
        entry = validated[0]
        key = (entry["type"], entry["norm_name"])
        if key not in seen_keys:
            seen_keys.add(key)
            out.append(entry)
        if len(out) >= MAX_SEED_ENTITIES:
            break
    return tuple(out)


def _row_to_theme(row: Any, default_db_path: str) -> KnowledgeBaseInfo:
    d = dict(row)
    tid = int(d.get("id", 0))
    is_def = bool(d.get("is_personal", tid == 0))
    db_p = str(d.get("db_path") or "").strip() or default_db_path
    kt = d.get("knowledge_type")
    raw_eff_kt = d.get("effective_knowledge_type")
    # A personal knowledge base has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1, migration v85): it reads as None, also when an old row has a value.
    eff_kt = None if is_def else (str(raw_eff_kt) if raw_eff_kt in ("real", "fictional") else (str(kt) if kt in ("real", "fictional") else None))
    raw_wv_ts = d.get("worldview_updated_at")
    wv_ts = float(raw_wv_ts) if raw_wv_ts is not None else None
    raw_scribe_state = str(d.get("scribe_federation_state") or "disabled")
    scribe_state = raw_scribe_state if raw_scribe_state in SCRIBE_FEDERATION_STATES else "disabled"
    raw_scribe_vis = d.get("scribe_note_visibility")
    scribe_vis = str(raw_scribe_vis) if raw_scribe_vis in SCRIBE_NOTE_VISIBILITIES else None
    raw_scribe_scope = str(d.get("scribe_federation_scope") or "local_only")
    scribe_scope = raw_scribe_scope if raw_scribe_scope in SCRIBE_FEDERATION_SCOPES else "local_only"
    raw_term_at = d.get("scribe_terminated_at")
    scribe_term_at = float(raw_term_at) if raw_term_at is not None else None
    raw_term_by = d.get("scribe_terminated_by_account_id")
    scribe_term_by = int(raw_term_by) if raw_term_by is not None else None
    if is_def:
        scribe_state = "disabled"
        scribe_vis = None
        scribe_scope = "local_only"
        scribe_term_at = None
        scribe_term_by = None
    return KnowledgeBaseInfo(
        id=tid,
        seq=int(d.get("seq", tid)),
        label=str(d.get("label", "")),
        description=str(d.get("description", "")),
        db_path=db_p,
        is_personal=is_def,
        is_public=bool(d.get("is_public", 1)),
        fqdn=validate_fqdn(d.get("fqdn")),
        ga_measurement_id=validate_ga_measurement_id(d.get("ga_measurement_id")),
        presentation_enabled=bool(d.get("presentation_enabled", 0)),
        created_at=float(d.get("created_at", 0.0)),
        updated_at=float(d.get("updated_at", 0.0)),
        # 열이 없는 행은 v15 이전 DB(관리자 것)다. v15 DB의 NULL은 이관 결함이므로 거부한다.
        account_id=_owner_account_id(d, "knowledge_bases table", allow_none=True),
        created_by_account_id=d.get("created_by_account_id"),
        knowledge_type=kt,
        join_policy=str(d.get("join_policy") or "approval"),
        state=str(d.get("state") or "active"),
        archived_at=d.get("archived_at"),
        seed_entities=_stored_seed_entities(d.get("seed_entities")),
        # 열이 없는 행은 v16 이전 DB(읽기 전용 점검)다.
        number=_theme_number(d.get("number"), "themes table", tid),
        visibility_epoch=_visibility_epoch(d.get("visibility_epoch"), "themes table", tid),
        embed_provider=str(d.get("embed_provider") or "").strip(),
        embed_model=str(d.get("embed_model") or "").strip(),
        active_space_id=str(d["active_space_id"]).strip() if d.get("active_space_id") else None,
        target_space_id=str(d["target_space_id"]).strip() if d.get("target_space_id") else None,
        effective_knowledge_type=eff_kt,
        worldview_updated_at=wv_ts,
        scribe_federation_state=scribe_state,
        scribe_note_visibility=scribe_vis,
        scribe_federation_scope=scribe_scope,
        scribe_terminated_at=scribe_term_at,
        scribe_terminated_by_account_id=scribe_term_by,
    )


class KnowledgeBaseManager:
    """테마 레지스트리 및 단일 데이터베이스 기반 테마 분할 관리자."""

    # 새 테마 번호의 밀리초 시계. None이면 현재 시각이다. 테스트가 같은 밀리초 충돌을 재현할 때만 바꾼다.
    _number_clock: Callable[[], int] | None = None

    def __init__(
        self,
        base_settings: Settings | None = None,
        *,
        writable: bool = True,
    ) -> None:
        self.settings = base_settings or get_settings()
        self.writable = writable
        self._themes: dict[int, KnowledgeBaseInfo] = {}
        self._fqdn_to_kb_id: dict[str, int] = {}
        self._next_seq: int = 1
        # Rows that are neither a personal nor a shared knowledge base (design Section 12.2 step 3): no route serves them; the admin page lists them.
        self._unavailable: dict[int, tuple[KnowledgeBaseInfo, str]] = {}
        # The change token of the DB at the last load (``dbm.db_change_token``). ``reload`` reads the rows again only when the token is different or None.
        self._loaded_token: tuple[int, int, int, int] | None = None
        # One load at a time: without the lock, a thread with old rows could store them after a thread with new rows, together with the new token.
        self._reload_lock = threading.RLock()
        # A writable manager prepares the DB file in its first reload (``init_db`` included), once for each process.
        self.reload()

    def _rebuild_fqdn_index(self) -> None:
        idx: dict[str, int] = {}
        for t in self._themes.values():
            if t.fqdn:
                idx[t.fqdn.lower()] = t.id
        self._fqdn_to_kb_id = idx

    def get_kb_by_fqdn(self, fqdn: str | None) -> KnowledgeBaseInfo | None:
        """FQDN 호스트명으로 등록된 테마를 검색. 미등록 시 None."""
        if not fqdn:
            return None
        self.reload()
        cleaned = str(fqdn).strip().lower()
        if ":" in cleaned:
            cleaned = cleaned.split(":", 1)[0]
        tid = self._fqdn_to_kb_id.get(cleaned)
        if tid is not None and tid in self._themes:
            return self._themes[tid]
        return None

    def get_registered_fqdns(self) -> set[str]:
        """현재 등록된 모든 테마의 FQDN 호스트명 집합 반환."""
        self.reload()
        return set(self._fqdn_to_kb_id.keys())

    def has_registered_fqdn(self, fqdn: str | None) -> bool:
        """해당 FQDN이 특정 테마의 서비스 도메인으로 등록되어 있는지 여부."""
        if not fqdn:
            return False
        self.reload()
        cleaned = str(fqdn).strip().lower()
        if ":" in cleaned:
            cleaned = cleaned.split(":", 1)[0]
        return cleaned in self._fqdn_to_kb_id

    def has_any_ga_enabled(self) -> bool:
        """등록된 테마 중 하나라도 GA4 측정 ID를 사용하는지 확인."""
        self.reload()
        return any(bool(t.ga_measurement_id) for t in self._themes.values())

    def reload(self) -> None:
        """Load the knowledge bases from the table ``knowledge_bases`` of ``claire.db``. The database is the only source.

        ``data/themes.json`` is retired (claire.db version 27, design Section 12.1 step 3): the first writable load inserts the entries that are only in the file, as the old code did, and then renames the file to ``themes.json.retired``. No code reads or writes it after that.

        A writable load prepares the DB file only once in each process (``_prepared_db_files``); each later load only reads the rows.

        Each read method calls ``reload``. The call reads the rows only when the DB changed after the last load (``dbm.db_change_token``): a request asks for a knowledge base some times, and a read of all rows for each of them was the largest part of a small request. A legacy input (``themes.json``, a theme DB) that a person puts in the data directory of a running server is thus imported at the first load after the next change of the DB.
        """
        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        # The token comes before the read: a commit between the two makes the next token different, and the next call reads again.
        with self._reload_lock:
            token = dbm.db_change_token(db_file)
            if token is not None and token == self._loaded_token:
                return
            self._load(Path(db_file))
            self._loaded_token = token

    def _load(self, db_file: Path) -> None:
        """Read the rows (the body of ``reload``)."""
        if not self.writable:
            if not Path(db_file).is_file():
                if not self._themes or 0 not in self._themes:
                    self._themes = {0: self._build_default_theme()}
                self._rebuild_fqdn_index()
                return
            conn = dbm.connect_existing(db_file, readonly=True)
            try:
                try:
                    rows = conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()
                except (sqlite3.OperationalError, sqlite3.DatabaseError):
                    rows = []
                loaded, unavailable = self._split_by_kind(rows, str(db_file))
                if 0 not in loaded and 0 not in unavailable:
                    loaded[0] = self._build_default_theme()
                self._themes = loaded
                self._unavailable = unavailable
                self._next_seq = max((t.seq for t in [*loaded.values(), *(u[0] for u in unavailable.values())]), default=0) + 1
                self._rebuild_fqdn_index()
                return
            finally:
                conn.close()

        if self._load_prepared(Path(db_file)):
            return
        with _prepare_lock:
            # Another thread can prepare the file while this thread waits for the lock.
            if self._load_prepared(Path(db_file)):
                return
            self._prepare_and_load(Path(db_file))
            _prepared_db_files.add(str(Path(db_file).resolve()))

    def _legacy_inputs_present(self, db_file: Path) -> bool:
        """True when the data directory has a legacy registry file or a theme DB that is not migrated: only the full preparation imports them."""
        data_dir = Path(getattr(self.settings, "data_dir", None) or db_file.parent)
        if (data_dir / LEGACY_REGISTRY_FILENAME).is_file():
            return True
        themes_dir = data_dir / "themes"
        return themes_dir.is_dir() and any((d / "claire.db").is_file() for d in themes_dir.iterdir() if d.is_dir())

    def _load_prepared(self, db_file: Path) -> bool:
        """Read the rows of a DB file that this process prepared, without a migration and without a write. False when the file needs the full preparation: it is not prepared in this process, it is gone or replaced by a file of another schema, it has no row 0, it has a row of the old shape or a row without a number, or a legacy input is present."""
        if str(db_file.resolve()) not in _prepared_db_files or not db_file.is_file() or self._legacy_inputs_present(db_file):
            return False
        # The same connection as the full preparation. This path only reads.
        conn = dbm.connect(db_file)
        try:
            if dbm.stored_schema_version(conn) != dbm.SCHEMA_VERSION or dbm.stored_schema_lineage(conn) != dbm.SCHEMA_LINEAGE:
                return False
            rows = conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()
        finally:
            conn.close()
        if not any(int(r["id"]) == 0 for r in rows):
            return False
        # A row of the old shape (an owner and not personal) or a row without a number needs the conversion and the backfill of the full preparation.
        if any((not r["is_personal"] and r["account_id"] is not None) or r["number"] is None for r in rows):
            return False
        self._apply_rows(rows, str(db_file), legacy_next_seq=1)
        return True

    def _apply_rows(self, rows: Any, db_file: str, *, legacy_next_seq: int) -> None:
        loaded, unavailable = self._split_by_kind(rows, db_file)
        self._themes = loaded
        self._unavailable = unavailable
        max_seq = max((t.seq for t in [*loaded.values(), *(u[0] for u in unavailable.values())]), default=0)
        self._next_seq = max(max_seq + 1, legacy_next_seq)
        self._rebuild_fqdn_index()

    def _prepare_and_load(self, db_file: Path) -> None:
        """Prepare the DB file (``init_db``, the legacy imports, the default row, the number backfill), then read the rows."""
        db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = dbm.connect(db_file)
        legacy_next_seq = 1
        try:
            dbm.init_db(conn)

            data_dir = getattr(self.settings, "data_dir", None) or db_file.parent
            themes_dir = Path(data_dir) / "themes"
            if themes_dir.is_dir() and any((d / "claire.db").is_file() for d in themes_dir.iterdir() if d.is_dir()):
                try:
                    log.info("Unmigrated theme databases detected in %s, starting migration...", themes_dir)
                    report = dbm.migrate_multi_db_to_single_db(conn, data_dir)
                    log.info("Theme migration completed: %s", report)
                except Exception as e:
                    log.warning("Auto-migration of theme databases failed: %s", e)

            rows = conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()
            existing_ids = {r["id"] for r in rows}
            legacy_next_seq = self._retire_legacy_registry(conn, existing_ids, db_file=str(db_file))

            if 0 not in existing_ids:
                self._insert_theme_row(conn, self._build_default_theme(), db_path=str(db_file))

            # Rows from the legacy paths have the old shape (an owner and not personal): convert them now (design Section 12.2).
            dbm._migrate_v28_convert_knowledge_bases(conn)
            # 레거시 경로(themes.json·다중 DB 가져오기)로 들어온 행에도 번호를 준다. DB가 번호의 원천이다.
            dbm.backfill_theme_numbers(conn)
            conn.commit()
            rows = conn.execute("SELECT * FROM knowledge_bases ORDER BY id").fetchall()
            self._apply_rows(rows, str(db_file), legacy_next_seq=legacy_next_seq)
        finally:
            conn.close()

    @staticmethod
    def _split_by_kind(rows: Any, default_db_path: str) -> tuple[dict[int, KnowledgeBaseInfo], dict[int, tuple[KnowledgeBaseInfo, str]]]:
        """Rows of the two kinds (personal, shared) and the rows that break the kinds (unavailable, with the reason)."""
        from . import kb_collab

        loaded: dict[int, KnowledgeBaseInfo] = {}
        unavailable: dict[int, tuple[KnowledgeBaseInfo, str]] = {}
        for r in rows:
            t = _row_to_theme(r, default_db_path=default_db_path)
            reason = kb_collab.kind_violation_reason(t.is_personal, t.account_id, t.is_public, t.knowledge_type)
            if reason:
                unavailable[t.id] = (t, reason)
            else:
                loaded[t.id] = t
        return loaded, unavailable

    def unavailable_kbs(self) -> list[tuple[KnowledgeBaseInfo, str]]:
        """The rows that no route serves, with the reason (for the admin page)."""
        self.reload()
        return [self._unavailable[k] for k in sorted(self._unavailable)]

    def _retire_legacy_registry(self, conn: sqlite3.Connection, existing_ids: set[int], *, db_file: str) -> int:
        """Insert the entries that are only in ``data/themes.json`` (the admin owns an entry without ``account_id``), then rename the file to ``themes.json.retired``. Return the ``next_seq`` of the file (1 when there is no file).

        A file that cannot be read stays where it is, and the start continues without it (operator rule); the log gets a warning.
        """
        data_dir = getattr(self.settings, "data_dir", None)
        if data_dir is None:
            return 1
        path = Path(data_dir) / LEGACY_REGISTRY_FILENAME
        if not path.is_file():
            return 1
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("registry root must be an object")
            entries = raw.get("themes", [])
            if isinstance(entries, dict):
                entries = list(entries.values())
            if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
                raise ValueError("themes must be a list of objects")
            next_seq = int(raw.get("next_seq", 1))
        except Exception as exc:  # noqa: BLE001
            log.warning("legacy registry %s cannot be read; it stays as it is: %s", path, exc)
            return 1
        for item in entries:
            t_info = KnowledgeBaseInfo.from_legacy_registry_entry(item)
            if t_info.id not in existing_ids:
                self._insert_theme_row(conn, t_info, db_path=db_file)
                existing_ids.add(t_info.id)
        conn.commit()
        target = path.with_name(LEGACY_REGISTRY_FILENAME + ".retired")
        if target.exists():
            target = path.with_name(f"{LEGACY_REGISTRY_FILENAME}.retired.{int(time.time())}")
        os.replace(path, target)
        log.info("legacy registry %s is retired as %s", path, target.name)
        return next_seq

    @staticmethod
    def _insert_theme_row(conn: sqlite3.Connection, theme: KnowledgeBaseInfo, *, db_path: str) -> None:
        """레지스트리에만 있던 테마(또는 Theme 0)를 themes 행으로 넣는다. 이미 있으면 그대로 둔다.

        항목에 번호가 있고 아직 쓰이지 않았으면 그 번호를 지킨다. 없거나 이미 쓰였으면 NULL로 두고 ``backfill_theme_numbers``가 채운다.
        """
        number = theme.number
        if number is not None and conn.execute(
            "SELECT 1 FROM knowledge_bases WHERE number=?", (number,)
        ).fetchone() is not None:
            number = None
        eff_kt = None if theme.is_personal else (theme.effective_knowledge_type or theme.knowledge_type)  # a personal knowledge base has no knowledge type (U1)
        wv_ts = theme.worldview_updated_at if theme.worldview_updated_at is not None else (theme.updated_at or time.time())
        conn.execute(
            """
            INSERT OR IGNORE INTO knowledge_bases (
                id, seq, label, description, icon, db_path,
                is_personal, is_public,
                fqdn, ga_measurement_id, sorcerer,
                presentation_enabled, created_at, updated_at, account_id,
                number, visibility_epoch, embed_provider, embed_model,
                effective_knowledge_type, worldview_updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                theme.id,
                theme.seq,
                theme.stored_label,
                theme.stored_description,
                "",
                db_path,
                int(theme.is_personal),
                int(theme.is_public),
                theme.fqdn,
                theme.ga_measurement_id,
                "",
                int(theme.presentation_enabled),
                theme.created_at,
                theme.updated_at,
                theme.account_id,
                number,
                theme.visibility_epoch,
                theme.embed_provider or None,
                theme.embed_model or None,
                eff_kt,
                wv_ts,
            ),
        )

    def _build_default_theme(self) -> KnowledgeBaseInfo:
        now = time.time()
        db_path = getattr(self.settings, "db_path", None)
        if db_path is None:
            db_file = getattr(self.settings, "db_file", None)
            db_path = str(db_file) if db_file is not None else "data/claire.db"

        return KnowledgeBaseInfo(
            id=0,
            seq=0,
            label="",
            description="",
            db_path=str(db_path),
            is_personal=True,
            is_public=True,
            presentation_enabled=False,
            created_at=now,
            updated_at=now,
            account_id=dbm.ADMIN_ACCOUNT_ID,
            effective_knowledge_type=None,
            worldview_updated_at=now,
        )

    def list_kbs(
        self,
        *,
        include_private: bool = True,
        host: str | None = None,
    ) -> list[KnowledgeBaseInfo]:
        """등록된 테마 목록을 일련번호 순서로 반환.

        include_private=True 인 경우 모든 테마 반환. include_private=False 인 경우 (익명 사용자):
          - host가 특정 테마의 전용 FQDN인 경우: 해당 FQDN 테마만 반환 (is_public=True).
          - host가 기본 도메인(또는 미지정)인 경우: FQDN이 설정되지 않은 공개 테마만 반환 (기본 지식베이스 및 일반 공개 테마).
        """
        self.reload()
        themes = sorted(self._themes.values(), key=lambda t: t.id)
        if include_private:
            return themes

        cleaned_host = ""
        if host:
            cleaned_host = str(host).strip().lower()
            if ":" in cleaned_host:
                cleaned_host = cleaned_host.split(":", 1)[0].strip()

        if cleaned_host and cleaned_host in self._fqdn_to_kb_id:
            dedicated_tid = self._fqdn_to_kb_id[cleaned_host]
            if dedicated_tid is not None:
                return [t for t in themes if t.id == dedicated_tid and t.is_public]

        return [t for t in themes if t.is_public and (not t.fqdn or t.is_personal)]

    def get_kb(
        self,
        theme_ref: int | str | None,
        *,
        include_private: bool = True,
        label_match: Literal["exact", "partial"] = "exact",
    ) -> KnowledgeBaseInfo:
        """일련번호(int/str) 또는 레이블로 테마를 검색. 찾지 못하면 다른 테마로 대신하지 않는다(PRINCIPLES C1).

        - theme_ref 가 None 이거나 빈 문자열이면 기본 테마. 참조를 생략한 경우의 기본값이다.
        - 일련번호(숫자) 일치 우선.
        - 레이블(대소문자 무시 정확 일치) 차선.
        - label_match="partial" 이면 마지막으로 레이블 부분 일치(처음 걸린 테마)를 시도한다. 사람이 직접 입력하는 CLI `--theme`과 텔레그램 `/theme`만 쓴다.
        - 찾지 못했거나 접근할 수 없으면 KnowledgeBaseNotFound. include_private=False 이면 비공개 테마가 접근 불가다.
        """
        if label_match not in ("exact", "partial"):
            raise ValueError(f"알 수 없는 label_match 값입니다: {label_match!r}")
        self.reload()
        found: KnowledgeBaseInfo | None = None
        if theme_ref is None or str(theme_ref).strip() == "":
            try:
                found = self.personal_kb_for(dbm.ADMIN_ACCOUNT_ID)
            except KnowledgeBaseNotFound:
                found = next((t for t in self._themes.values() if t.is_personal), self._themes.get(0, self._build_default_theme()))
        else:
            ref_str = str(theme_ref).strip()
            # 1. Match internal ID or external 64-bit number
            if ref_str.isascii() and ref_str.isdigit():
                try:
                    is_internal, val = ids.parse_internal_id_or_number(ref_str)
                except ValueError:
                    is_internal, val = False, -1
                if is_internal:
                    found = self._themes.get(val)
                elif val > 0:
                    try:
                        found = self.get_kb_by_number(val)
                    except KnowledgeBaseNotFound:
                        found = None

            # 2. 레이블 정확 일치 (대소문자 무시)
            if found is None:
                ref_lower = ref_str.lower()
                for t in self._themes.values():
                    if t.label.lower() == ref_lower:
                        found = t
                        break

            # 3. 레이블 부분 일치 (사람이 입력하는 진입점에서만 요청)
            if found is None and label_match == "partial":
                ref_lower = ref_str.lower()
                for t in self._themes.values():
                    if ref_lower in t.label.lower():
                        found = t
                        break

        if found is None:
            raise KnowledgeBaseNotFound(theme_ref)
        if not include_private:
            if not found.is_public:
                raise KnowledgeBaseNotFound(theme_ref)
        return found

    def get_kb_by_number(self, number: int) -> KnowledgeBaseInfo:
        """외부 번호로 찾는다. 없으면 ``KnowledgeBaseNotFound``. 가시성 판정은 호출자 몫이다(§6.3)."""
        if isinstance(number, bool) or not isinstance(number, int):
            raise KnowledgeBaseNotFound(number)
        self.reload()
        for theme in self._themes.values():
            if theme.number == number:
                return theme
        raise KnowledgeBaseNotFound(number)

    def get_kb_by_reference(self, raw: str | int | None) -> KnowledgeBaseInfo:
        """The parameter ``kb``: the external number only (CT23). No internal ID, no label, no default. Else ``KnowledgeBaseNotFound``. The caller checks the access."""
        if raw is None or isinstance(raw, bool):
            raise KnowledgeBaseNotFound(raw)
        text = str(raw).strip()
        if not text or not text.isascii() or not text.isdigit():
            raise KnowledgeBaseNotFound(raw)
        try:
            number = ids.parse_public_id(text)
        except ValueError:
            raise KnowledgeBaseNotFound(raw) from None
        return self.get_kb_by_number(number)

    def resolve_cli_kb(self, raw_ref: int | str | None, *, include_private: bool = True, allow_partial_label: bool = False) -> KnowledgeBaseInfo:
        """Resolve a CLI knowledge base reference by number, internal ID, personal alias, or label."""
        if isinstance(raw_ref, bool):
            raise KnowledgeBaseNotFound(raw_ref)
        if raw_ref is None or str(raw_ref).strip() == "":
            return self.get_kb(None, include_private=include_private, label_match="exact")
        self.reload()
        ref_str = str(raw_ref).strip()
        if ref_str.casefold() == "personal":
            found = self.personal_kb_for(dbm.ADMIN_ACCOUNT_ID)
            if not include_private and not found.is_public:
                raise KnowledgeBaseNotFound(raw_ref)
            return found
        try:
            found = self.get_kb_by_reference(ref_str)
        except KnowledgeBaseNotFound:
            found = None
        if found is not None:
            if not include_private and not found.is_public:
                raise KnowledgeBaseNotFound(raw_ref)
            return found
        if ref_str.isascii() and ref_str.isdigit():
            try:
                is_internal, val = ids.parse_internal_id_or_number(ref_str)
            except ValueError:
                raise KnowledgeBaseNotFound(raw_ref) from None
            if is_internal and val in self._themes:
                found = self._themes[val]
                if not include_private and not found.is_public:
                    raise KnowledgeBaseNotFound(raw_ref)
                return found
            raise KnowledgeBaseNotFound(raw_ref)
        ref_lower = ref_str.lower()
        exact_matches = [t for t in self._themes.values() if t.label.lower() == ref_lower]
        if len(exact_matches) > 1:
            raise KnowledgeBaseNotFound(f"ambiguous KB label: {ref_str}")
        if len(exact_matches) == 1:
            found = exact_matches[0]
            if not include_private and not found.is_public:
                raise KnowledgeBaseNotFound(raw_ref)
            return found
        if allow_partial_label:
            partial_matches = [t for t in self._themes.values() if ref_lower in t.label.lower()]
            if len(partial_matches) > 1:
                raise KnowledgeBaseNotFound(f"ambiguous KB label: {ref_str}")
            if len(partial_matches) == 1:
                found = partial_matches[0]
                if not include_private and not found.is_public:
                    raise KnowledgeBaseNotFound(raw_ref)
                return found
        raise KnowledgeBaseNotFound(raw_ref)

    def list_account_kbs(self, account_id: int) -> list[KnowledgeBaseInfo]:
        """그 계정의 테마를 번호 내림차순으로. 가시성 필터는 호출자 몫이다(§7.6)."""
        self.reload()
        owned = [t for t in self._themes.values() if t.account_id == account_id]
        # 번호가 없는 행(읽기 전용으로 연 v16 이전 DB)은 맨 뒤에 내부 ID 내림차순으로 둔다.
        return sorted(
            owned,
            key=lambda t: (t.number is not None, t.number or 0, t.id),
            reverse=True,
        )

    def list_shared_kbs(self, *, knowledge_type: str | None = None) -> list[KnowledgeBaseInfo]:
        """The shared knowledge bases that routes serve, newest first. ``knowledge_type`` selects one type (design Section 7, ``/kb?knowledge_type=``)."""
        if knowledge_type is not None and knowledge_type not in _themes_store.KNOWLEDGE_TYPES:
            raise ValueError(f"invalid knowledge type: {knowledge_type!r}")
        self.reload()
        shared = [t for t in self._themes.values() if t.is_shared and (knowledge_type is None or t.knowledge_type == knowledge_type)]
        return sorted(shared, key=lambda t: (t.number is not None, t.number or 0, t.id), reverse=True)

    def list_selectable_kbs(self, account_id: int) -> list[KnowledgeBaseInfo]:
        """The knowledge bases that the selector of an account shows: its personal knowledge base, then all shared knowledge bases (they are public, CT5), newest first."""
        self.reload()
        shared = sorted(
            (t for t in self._themes.values() if t.is_shared),
            key=lambda t: (t.number is not None, t.number or 0, t.id),
            reverse=True,
        )
        return [*self.list_account_kbs(account_id), *shared]

    def personal_kb_for(self, account_id: int) -> KnowledgeBaseInfo:
        """그 계정의 ``is_personal=1`` 테마. 없으면 ``KnowledgeBaseNotFound``(C1)."""
        self.reload()
        for theme in sorted(self._themes.values(), key=lambda t: t.id):
            if theme.account_id == account_id and theme.is_personal:
                return theme
        raise KnowledgeBaseNotFound(f"default theme of account {account_id}")

    def define_kb(
        self,
        label: str,
        *,
        description: str = "",
        is_personal: bool = False,
        is_public: bool = True,
        fqdn: str = "",
        ga_measurement_id: str = "",
        presentation_enabled: bool = False,
        account_id: int = dbm.ADMIN_ACCOUNT_ID,
        knowledge_type: str | None = None,
        seed_entities: Any = None,
        scribe_federation: bool = False,
        scribe_note_visibility: str | None = None,
        scribe_federation_scope: str = "local_only",
        contributor_accounts: Sequence[str | int] | None = None,
        copy_members_from_kbs: Sequence[str | int] | None = None,
        contributor_role: str = "member",
    ) -> KnowledgeBaseInfo:
        """Make a knowledge base.

        ``seed_entities``: at most 20 names, for a shared knowledge base only (design Section 10.1).

        - ``is_personal=True``: the one personal knowledge base of ``account_id`` (CT1). It has no knowledge type.
        - Else a shared knowledge base (CT2, CT3): it has no owner, is public, and needs ``knowledge_type`` (``real`` or ``fictional``, CT12; there is no default). ``account_id`` is the founder: it becomes ``created_by_account_id`` and the first moderator (CT8). Labels need not be unique.
        """
        seeds: tuple[dict[str, Any], ...] = ()
        if is_personal:
            if knowledge_type is not None:
                raise ValueError("a personal knowledge base has no knowledge type")
            if seed_entities or scribe_federation or scribe_note_visibility is not None or scribe_federation_scope != "local_only" or contributor_accounts or copy_members_from_kbs:
                raise ValueError("kb_shared_only")
            scribe_state = "disabled"
            scribe_vis: str | None = None
            scribe_scope = "local_only"
        else:
            if knowledge_type not in ("real", "fictional"):
                raise ValueError("knowledge_type_required")
            if not is_public:
                raise ValueError("a shared knowledge base is always public")
            if seed_entities is not None:
                seeds = validate_seed_entities(seed_entities)
            if contributor_role not in CONTRIBUTOR_ROLES:
                raise ValueError("contributor_role_invalid")
            if scribe_federation_scope not in SCRIBE_FEDERATION_SCOPES:
                raise ValueError("scribe_federation_scope_invalid")
            if scribe_federation:
                if scribe_note_visibility is None:
                    raise ValueError("scribe_note_visibility_required")
                if scribe_note_visibility not in SCRIBE_NOTE_VISIBILITIES:
                    raise ValueError("scribe_note_visibility_invalid")
                scribe_state = "active"
                scribe_vis = scribe_note_visibility
                scribe_scope = scribe_federation_scope
            else:
                if scribe_note_visibility is not None:
                    raise ValueError("scribe_federation_required")
                scribe_state = "disabled"
                scribe_vis = None
                scribe_scope = "local_only"

        # A personal knowledge base has no stored name (see ``personal_kb_label``).
        cleaned_label = "" if is_personal else str(label or "").strip()
        if not is_personal and not cleaned_label:
            raise ValueError("테마 레이블(이름)을 입력해야 합니다.")

        # O5: 테마 FQDN 입력은 폐지됐다. 매개변수는 호출부 정리 뒤 지운다.
        if str(fqdn or "").strip():
            raise ValueError(THEME_FQDN_RETIRED_MESSAGE)
        norm_fqdn = ""
        norm_ga = validate_ga_measurement_id(ga_measurement_id)

        self.reload()

        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        db_path = str(db_file)

        now = time.time()
        eff_kt = None if is_personal else knowledge_type  # a personal knowledge base has no knowledge type (U1)

        conn = dbm.connect(db_file)
        try:
            resolved_contributors: list[int] = []
            if not is_personal and (contributor_accounts or copy_members_from_kbs):
                resolved_contributors = resolve_bulk_contributor_ids(
                    conn,
                    founder_account_id=account_id,
                    contributor_accounts=contributor_accounts,
                    copy_members_from_kbs=copy_members_from_kbs,
                )

            seq = self._next_seq
            self._next_seq += 1

            theme = KnowledgeBaseInfo(
                id=seq,
                seq=seq,
                label=cleaned_label,
                description=str(description or "").strip(),
                db_path=db_path,
                is_personal=bool(is_personal),
                is_public=bool(is_public),
                fqdn=norm_fqdn,
                ga_measurement_id=norm_ga,
                presentation_enabled=bool(presentation_enabled),
                created_at=now,
                updated_at=now,
                account_id=account_id if is_personal else None,
                created_by_account_id=None if is_personal else account_id,
                knowledge_type=None if is_personal else knowledge_type,
                seed_entities=seeds,
                effective_knowledge_type=eff_kt,
                worldview_updated_at=now,
                scribe_federation_state=scribe_state,
                scribe_note_visibility=scribe_vis,
                scribe_federation_scope=scribe_scope,
            )

            salt = dbm.read_id_salt(conn)

            def _insert(number: int) -> None:
                conn.execute(
                    """
                    INSERT INTO knowledge_bases (
                        id, seq, label, description, icon, db_path,
                        is_personal, is_public,
                        fqdn, ga_measurement_id, sorcerer,
                        presentation_enabled, created_at, updated_at, account_id,
                        number, visibility_epoch, created_by_account_id, knowledge_type, seed_entities,
                        effective_knowledge_type, worldview_updated_at,
                        scribe_federation_state, scribe_note_visibility, scribe_federation_scope
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        theme.id,
                        theme.seq,
                        theme.stored_label,
                        theme.stored_description,
                        "",
                        theme.db_path,
                        int(theme.is_personal),
                        int(theme.is_public),
                        theme.fqdn,
                        theme.ga_measurement_id,
                        "",
                        int(theme.presentation_enabled),
                        theme.created_at,
                        theme.updated_at,
                        theme.account_id,
                        number,
                        theme.visibility_epoch,
                        theme.created_by_account_id,
                        theme.knowledge_type,
                        json.dumps(list(theme.seed_entities), ensure_ascii=False),
                        theme.effective_knowledge_type,
                        theme.worldview_updated_at,
                        theme.scribe_federation_state,
                        theme.scribe_note_visibility,
                        theme.scribe_federation_scope,
                    ),
                )

            # DB가 번호의 원천이다. 같은 밀리초 충돌은 UNIQUE 제약으로 잡고 seq를 올린다(§7.2).
            theme.number = ids.insert_with_timestamp_id(
                conn,
                table="knowledge_bases",
                column="number",
                salt=salt,
                insert=_insert,
                now_ms=self._number_clock,
                # Section 5.4: a knowledge base number is never a theme number.
                is_taken=lambda n: _themes_store.number_is_theme_number(conn, n),
            )
            if not is_personal:
                # CT8: the founder is the first moderator.
                from . import kb_collab

                kb_collab.add_membership(conn, kb_id=theme.id, account_id=account_id, role="moderator", state="active", now=now)
                for contrib_id in resolved_contributors:
                    kb_collab.add_membership(
                        conn,
                        kb_id=theme.id,
                        account_id=contrib_id,
                        role=contributor_role,
                        state="active",
                        decided_by_account_id=account_id,
                        now=now,
                    )
                if resolved_contributors:
                    kb_collab.log_moderation(
                        conn,
                        kb_id=theme.id,
                        actor_account_id=account_id,
                        action="bulk_add_members",
                        target=str(len(resolved_contributors)),
                        reason=contributor_role,
                        now=now,
                    )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        self._themes[seq] = theme
        self._rebuild_fqdn_index()
        log.info(
            "새 테마 #%d [%s] (공개: %s, FQDN: %s) 정의 완료 (경로: %s)",
            seq,
            cleaned_label,
            theme.is_public,
            norm_fqdn or "(없음)",
            db_path,
        )
        return theme

    def update_kb(
        self,
        kb_id: int | str,
        *,
        label: str | None = None,
        description: str | None = None,
        is_public: bool | None = None,
        fqdn: str | None = None,
        ga_measurement_id: str | None = None,
        presentation_enabled: bool | None = None,
        join_policy: str | None = None,
        knowledge_type: str | None = None,
        seed_entities: Any = None,
        state: str | None = None,
        scribe_federation: bool | None = None,
        scribe_federation_state: str | None = None,
        scribe_note_visibility: str | None = None,
        scribe_federation_scope: str | None = None,
        allow_worldview_override: bool = False,
        actor_account_id: int | None = None,
        reason: str | None = None,
        operation: str = "update_kb",
    ) -> KnowledgeBaseInfo:
        """Update knowledge base label, description, visibility, GA ID, or presentation flag (physical file paths never change).

        Settings of a shared knowledge base only (design Section 10.1): ``join_policy`` (``open`` or ``approval``), ``knowledge_type``, ``seed_entities`` (at most 20 names), and ``state`` (``active`` or ``archived``). For a personal knowledge base each of them raises ``ValueError("kb_shared_only")``. A new knowledge type takes the knowledge base out of its themes: a theme has one type (CT18). Transitions from ``fictional`` to ``real`` are blocked by the unidirectional worldview firewall unless ``allow_worldview_override=True`` with ``actor_account_id`` and a valid ``reason``.

        ``fqdn``은 폐지됐다(O5). 비어 있지 않으면 ``ValueError``, 빈 값은 아무것도 바꾸지 않는다. 기존 ``knowledge_bases.fqdn`` 열은 지우지 않는다(A3).
        """
        if fqdn is not None and str(fqdn).strip():
            raise ValueError(THEME_FQDN_RETIRED_MESSAGE)

        self.reload()
        try:
            tid = int(kb_id)
            if tid not in self._themes:
                raise KeyError(f"존재하지 않는 테마 ID: {tid}")
        except (ValueError, TypeError):
            # 문자열 레이블/이름으로 지정된 경우 get_theme로 검색
            target = self.get_kb(kb_id)
            tid = target.id

        theme = self._themes[tid]
        updated = replace(theme)

        if label is not None:
            # The name of a personal knowledge base is interface text and does not change (owner decision 2026-12-04).
            if updated.is_personal:
                raise ValueError("kb_shared_only")
            cleaned_label = str(label).strip()
            if not cleaned_label:
                raise ValueError("테마 레이블은 비어 있을 수 없습니다.")
            # 동일 계정의 다른 테마와 레이블 중복 검사
            updated.label = cleaned_label

        if description is not None:
            # The description of a personal knowledge base is interface text and does not change (owner decision 2026-12-05).
            if updated.is_personal:
                raise ValueError("kb_shared_only")
            updated.description = str(description).strip()

        became_private = False
        if is_public is not None:
            new_public = bool(is_public)
            if updated.is_shared and not new_public:
                raise ValueError("a shared knowledge base is always public")
            if new_public != updated.is_public:
                became_private = not new_public
                updated.is_public = new_public
                # §5.4: 테마가 비공개로 바뀌거나 공개 상태가 바뀌면 visibility_epoch를 올리고 CDN에서 무효화
                updated.visibility_epoch += 1

        if ga_measurement_id is not None:
            updated.ga_measurement_id = validate_ga_measurement_id(ga_measurement_id)

        if presentation_enabled is not None:
            updated.presentation_enabled = bool(presentation_enabled)

        updated.updated_at = time.time()
        type_changed = False
        override_used = False
        old_effective_raw = theme.effective_knowledge_type
        # The knowledge type of a shared knowledge base before the change, with no default (U10): a knowledge base without a valid type fails closed in ``check_shared_transfer`` below.
        old_effective = next((value for value in (old_effective_raw, theme.knowledge_type) if value in _themes_store.KNOWLEDGE_TYPES), None)
        cleaned_reason: str | None = None
        if any(v is not None for v in (join_policy, knowledge_type, seed_entities, state, scribe_federation, scribe_federation_state, scribe_note_visibility, scribe_federation_scope)):
            if not updated.is_shared:
                raise ValueError("kb_shared_only")
            if updated.scribe_federation_state == "terminated" and (
                scribe_federation is not None
                or (scribe_federation_state is not None and scribe_federation_state != "terminated")
                or scribe_note_visibility is not None
                or scribe_federation_scope is not None
            ):
                raise ValueError("scribe_federation_terminated")
            if updated.scribe_federation_state == "active" and (scribe_federation is False or scribe_federation_state == "disabled"):
                raise ValueError("scribe_federation_use_terminate")
            if scribe_federation_state is not None:
                if scribe_federation_state not in SCRIBE_FEDERATION_STATES:
                    raise ValueError("scribe_federation_state_invalid")
                if scribe_federation_state == "terminated":
                    raise ValueError("use terminate_scribe_federation to terminate Scribe Federation")
                if scribe_federation_state == "active" and updated.scribe_federation_state == "disabled":
                    if (scribe_note_visibility or updated.scribe_note_visibility) not in SCRIBE_NOTE_VISIBILITIES:
                        raise ValueError("scribe_note_visibility_required")
                    updated.scribe_federation_state = "active"
            if scribe_federation is True and updated.scribe_federation_state == "disabled":
                if (scribe_note_visibility or updated.scribe_note_visibility) not in SCRIBE_NOTE_VISIBILITIES:
                    raise ValueError("scribe_note_visibility_required")
                updated.scribe_federation_state = "active"
            if scribe_note_visibility is not None:
                if scribe_note_visibility not in SCRIBE_NOTE_VISIBILITIES:
                    raise ValueError("scribe_note_visibility_invalid")
                updated.scribe_note_visibility = scribe_note_visibility
            if scribe_federation_scope is not None:
                if scribe_federation_scope not in SCRIBE_FEDERATION_SCOPES:
                    raise ValueError("scribe_federation_scope_invalid")
                updated.scribe_federation_scope = scribe_federation_scope
            if join_policy is not None:
                if join_policy not in JOIN_POLICIES:
                    raise ValueError("join_policy_invalid")
                updated.join_policy = join_policy
            if knowledge_type is not None:
                if knowledge_type not in _themes_store.KNOWLEDGE_TYPES:
                    raise ValueError("knowledge_type_invalid")
                old_knowledge_type = updated.knowledge_type
                if knowledge_type != old_effective:
                    from ..collaboration import worldview

                    # The rule between two shared knowledge bases (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): the units of the old type get the new type. ``fictional -> real`` needs the override of an administrator, with its audit row below.
                    worldview.check_shared_transfer(old_effective, knowledge_type, operation=operation, allow_override=allow_worldview_override)
                    if old_effective == "fictional" and knowledge_type == "real":
                        if actor_account_id is None:
                            raise worldview.WorldviewFirewallError(
                                "worldview_firewall_admin_only",
                                status_code=403,
                                source_worldview=old_effective,
                                target_worldview=knowledge_type,
                                operation=operation,
                                message="admin actor_account_id is required for worldview override",
                            )
                        try:
                            cleaned_reason = worldview.validate_override_reason(reason)
                        except worldview.WorldviewFirewallError as exc:
                            raise worldview.WorldviewFirewallError(
                                exc.code,
                                status_code=exc.status_code,
                                source_worldview=old_effective,
                                target_worldview=knowledge_type,
                                operation=operation,
                                message=str(exc),
                            ) from None
                        override_used = True
                    updated.effective_knowledge_type = knowledge_type
                    updated.worldview_updated_at = updated.updated_at
                type_changed = (knowledge_type != old_knowledge_type) or (updated.effective_knowledge_type != old_effective_raw)
                updated.knowledge_type = knowledge_type
            if seed_entities is not None:
                updated.seed_entities = validate_seed_entities(seed_entities)
            if state is not None:
                if state not in KB_STATES:
                    raise ValueError("state_invalid")
                if state != updated.state:
                    updated.state = state
                    updated.archived_at = updated.updated_at if state == "archived" else None

        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        conn = dbm.connect(db_file)
        try:
            conn.execute(
                """
                UPDATE knowledge_bases SET
                    label = ?,
                    description = ?,
                    is_public = ?,
                    fqdn = ?,
                    ga_measurement_id = ?,
                    presentation_enabled = ?,
                    visibility_epoch = ?,
                    join_policy = ?,
                    knowledge_type = ?,
                    effective_knowledge_type = ?,
                    worldview_updated_at = ?,
                    seed_entities = ?,
                    state = ?,
                    archived_at = ?,
                    scribe_federation_state = ?,
                    scribe_note_visibility = ?,
                    scribe_federation_scope = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    updated.stored_label,
                    updated.stored_description,
                    int(updated.is_public),
                    updated.fqdn,
                    updated.ga_measurement_id,
                    int(updated.presentation_enabled),
                    updated.visibility_epoch,
                    updated.join_policy,
                    updated.knowledge_type,
                    updated.effective_knowledge_type,
                    updated.worldview_updated_at,
                    json.dumps(list(updated.seed_entities), ensure_ascii=False),
                    updated.state,
                    updated.archived_at,
                    updated.scribe_federation_state,
                    updated.scribe_note_visibility,
                    updated.scribe_federation_scope,
                    updated.updated_at,
                    tid,
                ),
            )
            if type_changed:
                # A theme has one knowledge type: the theme rows of the old type go, and the next judgement run places the knowledge base in themes of the new type.
                _themes_store.delete_kb_rows(conn, tid)
                from . import layer_bridges as _layer_bridges

                _layer_bridges.on_worldview_changed(conn, kb_id=tid, now=updated.updated_at)
            if updated.state == "archived" and theme.state != "archived":
                from . import layer_bridges as _layer_bridges

                _layer_bridges.on_kb_removed_or_archived(conn, kb_id=tid, now=updated.updated_at)
            if override_used:
                from ..collaboration import worldview

                assert actor_account_id is not None and cleaned_reason is not None and updated.knowledge_type is not None and old_effective is not None
                worldview.record_worldview_override(
                    conn,
                    kb_id=tid,
                    actor_account_id=actor_account_id,
                    operation=operation,
                    from_worldview=old_effective,
                    to_worldview=updated.knowledge_type,
                    reason=cleaned_reason,
                    now=updated.updated_at,
                )
            if became_private:
                # Fedify 사이드카 설계 §9.4: 비공개 전환은 발행된 객체마다 Delete 작업을 만든다. visibility_epoch 증가와 같은 트랜잭션이다.
                from . import federation as federation_store

                federation_store.retract_objects(conn, kb_id=tid, now=updated.updated_at)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        self._themes[tid] = updated
        if updated.is_public != theme.is_public:
            try:
                from .media import trigger_cdn_invalidation

                trigger_cdn_invalidation([f"theme_{tid}"])
            except Exception:
                pass
        self._rebuild_fqdn_index()
        log.info("테마 #%d 메타데이터 수정 완료 (레이블: %s, FQDN: %s)", tid, updated.label, updated.fqdn or "(없음)")
        return updated

    def terminate_scribe_federation(
        self,
        kb_id: int | str,
        *,
        actor_account_id: int,
        now: float | None = None,
    ) -> KnowledgeBaseInfo:
        """Irreversibly terminate Scribe Federation on an active Shared KB."""
        self.reload()
        try:
            tid = int(kb_id)
            if tid not in self._themes:
                raise KeyError(f"존재하지 않는 테마 ID: {tid}")
        except (ValueError, TypeError):
            tid = self.get_kb(kb_id).id

        theme = self._themes[tid]
        if not theme.is_shared:
            raise ValueError("kb_shared_only")
        if theme.state == "archived":
            raise ValueError("kb_archived")
        if theme.scribe_federation_state == "terminated":
            raise ValueError("scribe_federation_terminated")
        if theme.scribe_federation_state != "active":
            raise ValueError("scribe_federation_not_active")

        ts = time.time() if now is None else float(now)
        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        conn = dbm.connect(db_file)
        try:
            cur = conn.execute(
                "UPDATE knowledge_bases SET scribe_federation_state='terminated', scribe_terminated_at=?, scribe_terminated_by_account_id=?, updated_at=? "
                "WHERE id=? AND scribe_federation_state='active'",
                (ts, int(actor_account_id), ts, tid),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValueError("scribe_federation_not_active")
            from . import kb_collab

            kb_collab.log_moderation(
                conn,
                kb_id=tid,
                actor_account_id=int(actor_account_id),
                action="scribe_terminate",
                target=ids.format_public_id(theme.number) if theme.number is not None else str(tid),
                now=ts,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        updated = replace(
            theme,
            scribe_federation_state="terminated",
            scribe_terminated_at=ts,
            scribe_terminated_by_account_id=int(actor_account_id),
            updated_at=ts,
        )
        self._themes[tid] = updated
        return updated

    def delete_kb(self, kb_id: int | str, *, purge: bool = False) -> KnowledgeBaseInfo:
        """지식 관리자: 테마 삭제 (기본 테마 id 0은 삭제 불가)."""
        self.reload()
        try:
            tid = int(kb_id)
            if tid not in self._themes:
                raise KeyError(f"존재하지 않는 테마 ID: {tid}")
        except (ValueError, TypeError):
            target = self.get_kb(kb_id)
            tid = target.id

        theme = self._themes[tid]

        if theme.is_personal:
            raise ValueError(f"기본 테마(ID {tid})는 삭제할 수 없습니다.")

        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        conn = dbm.connect(db_file)
        try:
            # Fedify 사이드카 설계 §9.4: 테마 삭제는 발행된 객체마다 tombstone과 Delete 작업을 만든다. 테마 행 삭제와 같은 트랜잭션이다(행 삭제가 federation_objects를 연쇄 삭제하기 전).
            from . import federation as federation_store
            from . import kb_cases as _kb_cases
            from . import layer_bridges as _layer_bridges

            def _cleanup_layer_bridge_rows() -> None:
                _layer_bridges.on_kb_removed_or_archived(conn, kb_id=tid)
                for sql, params in (
                    ("DELETE FROM cross_layer_bridge_suggestions WHERE source_kb_id = ? OR target_kb_id = ?", (tid, tid)),
                    ("DELETE FROM cross_layer_bridges WHERE source_kb_id = ?", (tid,)),
                    ("DELETE FROM kb_layer_subscriptions WHERE kb_id = ? OR target_kb_id = ?", (tid, tid)),
                    ("DELETE FROM theme_layer_subscriptions WHERE target_kb_id = ?", (tid,)),
                    ("DELETE FROM theme_layer_bridges WHERE target_kb_id = ? OR resolved_target_kb_id = ?", (tid, tid)),
                ):
                    try:
                        conn.execute(sql, params)
                    except sqlite3.OperationalError:
                        pass

            if purge:
                dbm.reset_graph(conn, kb_id=tid)
                _cleanup_layer_bridge_rows()
                _kb_cases.delete_kb_collab_rows(conn, tid)
                federation_store.retract_objects(conn, kb_id=tid, now=time.time())
                for tbl in (
                    "documents",
                    "document_snapshots",
                    "document_presentations",
                    "document_renditions",
                    "raw_inbox",
                    "extractions",
                    "proposals",
                    "jobs",
                    "refresh_queue",
                    "expand_queue",
                    "same_subject_shadow",
                    "purged_tombstones",
                    "syndication_dispatches",
                    *dbm.V20_RETIRED_SYNDICATION_TABLES,
                ):
                    try:
                        conn.execute(f"DELETE FROM {tbl} WHERE kb_id = ?", (tid,))
                    except sqlite3.OperationalError:
                        pass
                try:
                    permalinks.mark_kb_gone(conn, tid)
                except sqlite3.OperationalError:
                    pass
                conn.execute("DELETE FROM knowledge_bases WHERE id = ?", (tid,))
                conn.commit()
            else:
                # The PRAGMA has no effect in a transaction, so it comes before the first write.
                conn.execute("PRAGMA foreign_keys = OFF;")
                _cleanup_layer_bridge_rows()
                _kb_cases.delete_kb_collab_rows(conn, tid)
                federation_store.retract_objects(conn, kb_id=tid, now=time.time())
                conn.execute("DELETE FROM knowledge_bases WHERE id = ?", (tid,))
                conn.commit()
                conn.execute("PRAGMA foreign_keys = ON;")
        finally:
            conn.close()

        self._themes.pop(tid, None)
        self._rebuild_fqdn_index()

        log.info("테마 #%d [%s] 삭제 완료 (purge=%s)", tid, theme.label, purge)
        return theme

    def kb_data_counts(self, kb_id: int) -> dict[str, int]:
        """테마에 속한 문서·엔티티·관계 수. 삭제·리셋 dry-run 보고용(읽기 전용)."""
        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        conn = dbm.connect(db_file)
        try:
            return {
                key: conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE kb_id = ?", (kb_id,)).fetchone()[0]
                for key, tbl in (("documents", "documents"), ("entities", "entities"), ("relations", "relations"))
            }
        finally:
            conn.close()

    def reset_kb(self, kb_id: int | str) -> dict[str, Any]:
        """지식 관리자: 테마 고유 식별자(?theme=id) 및 메타데이터는 보존하고 내부 수집/그래프 데이터를 완전 초기화."""
        import sqlite3

        self.reload()
        try:
            tid = int(kb_id)
            if tid not in self._themes:
                raise KeyError(f"존재하지 않는 테마 ID: {tid}")
        except (ValueError, TypeError):
            target = self.get_kb(kb_id)
            tid = target.id

        theme = self._themes[tid]

        stats: dict[str, Any] = {
            "kb_id": tid,
            "theme_label": theme.label,
            "db_cleared": False,
            "deleted_documents": 0,
            "deleted_entities": 0,
            "deleted_relations": 0,
        }

        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        conn = dbm.connect(db_file)
        try:
            try:
                stats["deleted_documents"] = conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id = ?", (tid,)).fetchone()[0]
                stats["deleted_entities"] = conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id = ?", (tid,)).fetchone()[0]
                stats["deleted_relations"] = conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id = ?", (tid,)).fetchone()[0]
            except Exception:
                pass

            dbm.reset_graph(conn, kb_id=tid)

            for tbl in (
                "documents",
                "document_snapshots",
                "document_presentations",
                "document_renditions",
                "raw_inbox",
                "extractions",
                "proposals",
                "jobs",
                "refresh_queue",
                "expand_queue",
                "same_subject_shadow",
                "purged_tombstones",
                "syndication_dispatches",
                *dbm.V20_RETIRED_SYNDICATION_TABLES,
            ):
                try:
                    conn.execute(f"DELETE FROM {tbl} WHERE kb_id = ?", (tid,))
                except sqlite3.OperationalError:
                    pass
            try:
                permalinks.mark_kb_gone(conn, tid)
            except sqlite3.OperationalError:
                pass

            now = time.time()
            # 임베딩이 모두 지워졌으므로 고정도 푼다. 다음 첫 저장이 그때의 모델로 다시 고정한다(§10.4).
            conn.execute(
                "UPDATE knowledge_bases SET updated_at = ?, embed_provider = NULL, embed_model = NULL, active_space_id = NULL, target_space_id = NULL WHERE id = ?",
                (now, tid),
            )
            conn.commit()
            stats["db_cleared"] = True
        finally:
            conn.close()

        theme.updated_at = now
        theme.embed_provider = ""
        theme.embed_model = ""
        theme.active_space_id = None
        theme.target_space_id = None
        self._rebuild_fqdn_index()

        log.info(
            "테마 #%d [%s] 데이터 완전 초기화 완료 (URI: ?theme=%d, 문서: %d건, 엔티티: %d건, 관계: %d건 삭제)",
            tid,
            theme.label,
            tid,
            stats["deleted_documents"],
            stats["deleted_entities"],
            stats["deleted_relations"],
        )
        return stats

    def get_settings_for_kb(
        self,
        theme_ref: int | str | None = None,
        base_settings: Settings | Any | None = None,
    ) -> Any:
        """지정된 테마의 db_path 가 적용된 Settings 인스턴스를 반환. 없는(삭제된) 테마면 KnowledgeBaseNotFound."""
        theme = self.get_kb(theme_ref)
        base = base_settings or self.settings

        return self._settings_for_theme_info(theme, base)

    @staticmethod
    def _settings_for_theme_info(theme: KnowledgeBaseInfo, base: Settings | Any) -> Any:
        """글로벌 설정을 유지하고 테마별 저장 경로 및 테마 설정을 적용한다."""
        db_file = getattr(base, "db_file", Path("data/claire.db"))
        db_path = str(db_file)

        if hasattr(base, "model_copy"):
            override = {
                "db_path": db_path,
                "db_file": db_file,
                "kb_id": theme.id,
            }
            return base.model_copy(update=override)

        import copy

        st = copy.copy(base)
        st.db_file = db_file
        if hasattr(st, "db_path"):
            st.db_path = db_path
        st.kb_id = theme.id
        return st

    def active_kb_settings(
        self,
        base_settings: Settings | Any | None = None,
    ) -> list[tuple[KnowledgeBaseInfo, Any]]:
        """활성 테마와 경로가 적용된 설정을 테마 ID 순서로 반환한다."""
        base = base_settings or self.settings
        self.reload()
        return [
            (theme, self._settings_for_theme_info(theme, base))
            for theme in sorted(self._themes.values(), key=lambda item: item.id)
        ]

    def resolve_share_token(
        self, token: str, *, include_hidden: bool = True
    ) -> tuple[int, str, dict[str, Any]] | None:
        """단일 통합 SQLite DB에서 공유 토큰의 (kb_id, document_id, doc_dict)를 단일 쿼리로 자동 해소."""
        from .queries import document_detail

        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        if not Path(db_file).is_file():
            return None

        try:
            conn = dbm.connect_existing(Path(db_file), readonly=True)
            try:

                found = permalinks.resolve(conn, token)
                row = found if found is not None and found.kind == "document" and found.gone_at is None else None
                if row:
                    tid = row.kb_id
                    doc_id = row.target
                    tdoc = document_detail(conn, doc_id, include_hidden=include_hidden, kb_id=tid)
                    if tdoc:
                        return (tid, doc_id, tdoc)
                    # Cross-theme self-healing fallback
                    targets = self.resolve_document_targets(doc_id=doc_id)
                    for target in targets:
                        target_tid = target.get("kb_id", 0)
                        if target_tid != tid:
                            tdoc_fallback = document_detail(
                                conn, doc_id, include_hidden=include_hidden, kb_id=target_tid
                            )
                            if tdoc_fallback:
                                return (target_tid, doc_id, tdoc_fallback)
            finally:
                conn.close()
        except Exception:
            pass
        return None

    def resolve_document_targets(
        self,
        target: str | None = None,
        *,
        doc_id: str | None = None,
        url: str | None = None,
        canonical_url: str | None = None,
        token: str | None = None,
        pattern: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """등록된 테마 DB들을 검색하여 입력값(target, doc_id, url, token 등)과 일치하는 문서 목록을 반환.

        각 결과 딕셔너리에는 kb_id, theme_label, db_file 정보가 함께 포함된다. 정확 일치(id, doc_id, token, share_token) 항목이 존재할 경우 해당 항목들을 우선 반환한다.
        """
        self.reload()
        db_file = getattr(self.settings, "db_file", None) or Path("data/claire.db")
        if not Path(db_file).is_file():
            return []

        try:
            conn = dbm.connect_existing(Path(db_file), readonly=True)
            try:
                matched = dbm.resolve_document_targets(
                    conn,
                    target=target,
                    doc_id=doc_id,
                    url=url,
                    canonical_url=canonical_url,
                    token=token,
                    pattern=pattern,
                    limit=limit,
                )
                exact_matches: list[dict[str, Any]] = []
                url_matches: list[dict[str, Any]] = []
                pattern_matches: list[dict[str, Any]] = []

                for m in matched:
                    tid = m.get("kb_id", 0)
                    t_info = self._themes.get(tid)
                    m["kb_id"] = tid
                    m["theme_label"] = t_info.label if t_info else (personal_kb_label() if tid == 0 else f"테마 #{tid}")
                    m["db_file"] = str(db_file)

                    mb = m.get("matched_by", "")
                    if mb in ("id", "doc_id", "token", "share_token"):
                        exact_matches.append(m)
                    elif mb in ("url", "canonical_url"):
                        url_matches.append(m)
                    else:
                        pattern_matches.append(m)

                if exact_matches:
                    return exact_matches
                if url_matches:
                    return url_matches
                return pattern_matches[:limit]
            finally:
                conn.close()
        except Exception:
            return []

        if exact_matches:
            return exact_matches
        if url_matches:
            return url_matches
        return pattern_matches[:limit]


def bump_kb_visibility_epoch(
    conn: sqlite3.Connection,
    kb_id: int,
    *,
    invalidated_keys: list[str] | None = None,
) -> int:
    """Increment visibility_epoch of a theme and invoke CDN invalidation hook (설계 §5.4)."""
    conn.execute(
        "UPDATE knowledge_bases SET visibility_epoch = visibility_epoch + 1, updated_at = ? WHERE id = ?",
        (time.time(), int(kb_id)),
    )
    conn.commit()
    row = conn.execute("SELECT visibility_epoch FROM knowledge_bases WHERE id = ?", (int(kb_id),)).fetchone()
    epoch = row[0] if row else 1
    if invalidated_keys:
        try:
            from .media import trigger_cdn_invalidation
            trigger_cdn_invalidation(invalidated_keys)
        except Exception:
            pass
    return epoch




_default_manager: KnowledgeBaseManager | None = None


def get_kb_manager(settings: Settings | None = None) -> KnowledgeBaseManager:
    global _default_manager
    if settings is not None:
        return KnowledgeBaseManager(settings)
    if _default_manager is None:
        _default_manager = KnowledgeBaseManager()
    return _default_manager
