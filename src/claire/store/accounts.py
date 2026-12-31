"""계정 저장소와 자격증명의 계정 귀속 (설계 §8.2–§8.4, §13.1).

``accounts``, ``username_tombstones``, ``server_settings`` 테이블과 ``auth_sessions``·``oauth_tokens``의 ``account_id``·``authenticated_at`` 열을 다룬다. 스키마와 v15 이관은 `store.db`에 있다.

``AccountStore``는 호출자가 연 연결을 감싼다. 연결의 수명은 호출자가 정하고, 변경 메서드는 끝에서 커밋한다(`store.db`의 기존 함수와 같은 관례).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from ..core import ids
from ..core.timefmt import valid_zone_name
from ..accounts import username_policy
from ..accounts.username_policy import UsernameRejected
from ..accounts.languages import interface_locale, normalize_languages, parse_stored, to_stored
from ..accounts.ui_style_prefs import normalize_ui_style_id
from ..i18n.locales import LocaleCode
from ..ontology.label_language import parse_entity_language
from . import db as dbm
from . import permalinks
from . import themes as themes_store
from .raw import remove_artifact

__all__ = [
    "ADMIN_ACCOUNT_ID",
    "Account",
    "AccountNotFound",
    "AccountRole",
    "AccountStateError",
    "AccountStatus",
    "AccountStore",
    "CredentialBinding",
    "MEMBER_INVITES_SETTING_KEY",
    "SERVER_MODES",
    "ServerMode",
    "USERNAME_RENAME_HOLD_SECONDS",
    "UsernameChangeResult",
    "UsernameRejected",
    "create_account_session",
    "delete_session",
    "is_username_unique_violation",
    "mark_session_authenticated",
    "preview_release_username",
    "release_username",
    "revoke_other_sessions",
    "validate_oauth_binding",
    "validate_session_binding",
]

USERNAME_RENAME_HOLD_SECONDS = 7 * 86400.0

AccountRole = Literal["admin", "member"]
AccountStatus = Literal["setup_required", "active", "suspended", "deleting", "purged"]
# 서버 모드(§4). ``server_settings.mode``에 둔다. 행이 없으면 싱글 모드다(P2 이전 설치).
ServerMode = Literal["single", "network"]
SERVER_MODES: frozenset[str] = frozenset({"single", "network"})
MEMBER_INVITES_SETTING_KEY = "member_invites_enabled"
_MEMBER_INVITES_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "on"})
_MEMBER_INVITES_FALSE_VALUES: frozenset[str] = frozenset({"0", "false", "off"})

# v15 이관이 만드는 관리자 행. v15 이전 자격증명과 테마는 모두 이 계정의 것이다(§8.3, §8.4).
# 값(1)의 정의는 v15 이관과 자격증명 쓰기 함수가 있는 `store.db`에 하나만 둔다.
ADMIN_ACCOUNT_ID = dbm.ADMIN_ACCOUNT_ID

# 세션 자격증명 범위. create_account_session은 이 밖의 값을 거부한다(C1).
SESSION_SCOPES: frozenset[str] = frozenset({"owner", "write", "readonly"})

# v46: ``preferred_languages`` is the own list of the account (NULL: it follows the server default language); the next column is the list that applies.
_ACCOUNT_COLUMNS = (
    "id, public_id, username, role, status, display_name, profile_public, "
    "created_at, activated_at, delete_after, updated_at, preferred_languages, "
    "COALESCE(preferred_languages, (SELECT value FROM server_settings WHERE key='default_languages')), "
    "entity_language, personal_source_public, summary, time_zone, time_zone_seen, "
    "avatar_media_key, header_media_key, profile_fields_json, indexable, "
    "portable_did, portable_actor_path, portable_gateways_json, aliases_json, moved_to_iri, hide_collections, moved_locked, ui_style"
)

_PORTABLE_UNSET = object()

# 자격증명이 통하는 계정 상태. 그 밖의 상태(suspended 등)는 자격증명을 거부한다(§8.2).
CREDENTIAL_ACCEPTING_STATUSES: frozenset[str] = frozenset({"setup_required", "active"})


class AccountNotFound(LookupError):
    """계정이 없다."""


class AccountStateError(RuntimeError):
    """현재 상태에서 허용되지 않는 전이다. 예: ``active`` 계정에 ``complete_setup``."""


@dataclass(frozen=True, slots=True)
class Account:
    id: int
    public_id: int
    username: str | None
    role: AccountRole
    status: AccountStatus
    display_name: str
    profile_public: bool
    created_at: float
    activated_at: float | None
    delete_after: float | None
    updated_at: float
    # Interface locale ('en' or 'ko'): the first supported item of ``languages`` (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md). None only when no list applies (a database before v46).
    locale: LocaleCode | None = None
    # v46: the own list of the account; None means that the account follows the server default language.
    preferred_languages: tuple[str, ...] | None = None
    # The list that applies: the own list, else the server default language.
    languages: tuple[str, ...] = ()
    # Entity language of the viewer (ontology.label_language). None means the stored main labels.
    entity_language: str | None = None
    # v37: a reader other than the account sees the sources of the documents of its personal knowledge base.
    personal_source_public: bool = True
    # v42: plain-text profile bio exported as ActivityPub Person.summary and shown on User Home.
    summary: str = ""
    # v61: the IANA name that the person selected (None: automatic) and the IANA name that a browser of the account reported last (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7).
    time_zone: str | None = None
    time_zone_seen: str | None = None
    avatar_media_key: str | None = None
    header_media_key: str | None = None
    profile_fields: tuple[dict[str, str], ...] = ()
    indexable: bool = True
    portable_did: str | None = None
    portable_actor_path: str | None = None
    portable_gateways: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    moved_to_iri: str | None = None
    hide_collections: bool = False
    moved_locked: bool = False
    # v98: selected UI style ID; None means the account follows the server default UI style.
    ui_style: str | None = None


@dataclass(frozen=True, slots=True)
class CredentialBinding:
    """세션·OAuth 토큰을 검증한 결과. 토큰 값은 담지 않는다."""

    scope: str
    account_id: int
    # 마지막으로 사람이 인증한 시각(로그인, /setup, 부트스트랩 링크 교환). 단계 인증(§8.5)에 쓴다. OAuth는 None.
    authenticated_at: float | None
    # 감사용 식별자. 세션은 ``nonce``의 SHA-256 앞 16자 같은 비가역 값이며 토큰 값이 아니다.
    credential_id: str


@dataclass(frozen=True, slots=True)
class UsernameChangeResult:
    """Result of an account username change operation."""

    account: Account
    previous_username: str
    changed: bool
    case_only: bool
    retired_until: float | None
    federation_update_queued: bool


def is_username_unique_violation(exc: sqlite3.IntegrityError) -> bool:
    """Return True when the SQLite IntegrityError comes from the username unique constraint or case-insensitive index."""
    message = str(exc)
    return "accounts.username" in message or "idx_accounts_username_ci" in message


@dataclass(frozen=True, slots=True)
class NewMemberAccount:
    """The rows that `create_member_account` made: the values that name them exactly for `discard_new_member_account`."""

    account_id: int
    kb_id: int
    created_at: float


def create_member_account(conn: sqlite3.Connection, *, username: str, display_name: str, db_path: Path | str, now: float | None = None) -> NewMemberAccount:
    """Create one `active` member account and its personal knowledge base in one claire.db transaction, commit it, and return the rows that it made.

    The local signup and the IdP signup both call this function (external IdP completion design XI3). The caller gives a USERNAME that `validate_username` accepted. A retired USERNAME raises `UsernameRejected("retired")`; a USERNAME that another account has raises `sqlite3.IntegrityError` (`is_username_unique_violation`). On each error the transaction rolls back and nothing stays.
    """
    if conn.in_transaction:
        raise RuntimeError("create_member_account needs its own transaction boundary")
    now_ts = time.time() if now is None else now
    now_ms_val = int(now_ts * 1000)
    conn.execute("BEGIN IMMEDIATE")
    try:
        salt = dbm.read_id_salt(conn)
        store = AccountStore(conn)
        if store.is_username_retired(username, now=now_ts):
            raise UsernameRejected("retired")
        store.release_expired_tombstone(username.lower(), when=now_ts)
        account_holder: dict[str, int] = {}

        def _insert_account(candidate_public_id: int) -> None:
            cur = conn.execute(
                "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, 'member', 'active', ?, 0, ?, ?, ?)",
                (candidate_public_id, username, display_name, now_ts, now_ts, now_ts),
            )
            if cur.lastrowid is None:
                raise RuntimeError("the account insert returned no row ID")
            account_holder["id"] = cur.lastrowid

        ids.insert_with_timestamp_id(conn, table="accounts", column="public_id", salt=salt, insert=_insert_account, now_ms=lambda: now_ms_val)
        account_id = account_holder["id"]
        kb_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM knowledge_bases").fetchone()[0])
        kb_cols = dbm._column_names(conn, "knowledge_bases")
        has_worldview_cols = {"effective_knowledge_type", "worldview_updated_at"} <= kb_cols

        def _insert_kb(candidate_number: int) -> None:
            if has_worldview_cols:
                conn.execute(
                    "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, effective_knowledge_type, worldview_updated_at, created_at, updated_at, db_path) VALUES (?, ?, ?, '', ?, 1, 0, NULL, ?, ?, ?, ?)",
                    (kb_id, kb_id, candidate_number, account_id, now_ts, now_ts, now_ts, str(db_path)),
                )
            else:
                conn.execute(
                    "INSERT INTO knowledge_bases (id, seq, number, label, account_id, is_personal, is_public, created_at, updated_at, db_path) VALUES (?, ?, ?, '', ?, 1, 0, ?, ?, ?)",
                    (kb_id, kb_id, candidate_number, account_id, now_ts, now_ts, str(db_path)),
                )

        ids.insert_with_timestamp_id(conn, table="knowledge_bases", column="number", salt=salt, insert=_insert_kb, now_ms=lambda: now_ms_val + 1, is_taken=lambda n: themes_store.number_is_theme_number(conn, n))
        conn.commit()
        return NewMemberAccount(account_id=account_id, kb_id=kb_id, created_at=now_ts)
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def discard_new_member_account(conn: sqlite3.Connection, new: NewMemberAccount) -> None:
    """Delete the account row and the personal knowledge base row that `create_member_account` made a moment ago, and nothing else.

    The IdP signup calls this when the link of the external identity fails after the account commit (external IdP completion design XI3). The deletes name the rows by the exact values of `new`. If one of the two rows is not there as made, the function changes nothing and raises `RuntimeError`. `accounts.id` is `AUTOINCREMENT`, so SQLite does not give the ID of the deleted row to a later account.
    """
    if conn.in_transaction:
        raise RuntimeError("discard_new_member_account needs its own transaction boundary")
    conn.execute("BEGIN IMMEDIATE")
    try:
        kb = conn.execute("DELETE FROM knowledge_bases WHERE id = ? AND account_id = ? AND is_personal = 1 AND created_at = ?", (new.kb_id, new.account_id, new.created_at))
        account = conn.execute("DELETE FROM accounts WHERE id = ? AND role = 'member' AND created_at = ?", (new.account_id, new.created_at))
        if kb.rowcount != 1 or account.rowcount != 1:
            raise RuntimeError(f"account {new.account_id} is not the account that the signup made a moment ago")
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _normalize_lookup(username: str) -> str | None:
    """Return lowercase ASCII username for lookups, or None for non-ASCII input."""
    return username.lower() if username.isascii() else None


def _parse_profile_fields(raw: Any) -> tuple[dict[str, str], ...]:
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(loaded, list):
        return ()
    out: list[dict[str, str]] = []
    for item in loaded[:4]:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("value"), str):
            out.append({"name": item["name"], "value": item["value"]})
    return tuple(out)


def _parse_string_tuple(raw: Any) -> tuple[str, ...]:
    """Parse a JSON array of strings into a deduplicated tuple."""
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(loaded, list):
        return ()
    out: list[str] = []
    for item in loaded:
        if isinstance(item, str) and item and item not in out:
            out.append(item)
    return tuple(out)


def _row_to_account(row: sqlite3.Row | tuple) -> Account:
    (
        account_id, public_id, username, role, status, display_name, profile_public,
        created_at, activated_at, delete_after, updated_at, own_languages, applied_languages, entity_language, personal_source_public, summary, time_zone, time_zone_seen,
        avatar_media_key, header_media_key, profile_fields_json, indexable,
        portable_did, portable_actor_path, portable_gateways_json, aliases_json, moved_to_iri, hide_collections, moved_locked, ui_style,
    ) = tuple(row)
    own = parse_stored(None if own_languages is None else str(own_languages))
    applied = parse_stored(None if applied_languages is None else str(applied_languages)) or ()
    return Account(
        id=int(account_id),
        public_id=int(public_id),
        username=None if username is None else str(username),
        role=role,
        status=status,
        display_name=str(display_name),
        profile_public=bool(profile_public),
        created_at=float(created_at),
        activated_at=None if activated_at is None else float(activated_at),
        delete_after=None if delete_after is None else float(delete_after),
        updated_at=float(updated_at),
        locale=interface_locale(applied),
        preferred_languages=own,
        languages=applied,
        entity_language=None if entity_language is None else str(entity_language),
        personal_source_public=bool(personal_source_public),
        summary="" if summary is None else str(summary),
        time_zone=None if time_zone is None else str(time_zone),
        time_zone_seen=None if time_zone_seen is None else str(time_zone_seen),
        avatar_media_key=None if avatar_media_key is None else str(avatar_media_key),
        header_media_key=None if header_media_key is None else str(header_media_key),
        profile_fields=_parse_profile_fields(profile_fields_json),
        indexable=True if indexable is None else bool(indexable),
        portable_did=None if portable_did is None else str(portable_did),
        portable_actor_path=None if portable_actor_path is None else str(portable_actor_path),
        portable_gateways=_parse_string_tuple(portable_gateways_json),
        aliases=_parse_string_tuple(aliases_json),
        moved_to_iri=None if moved_to_iri is None else str(moved_to_iri),
        hide_collections=bool(hide_collections) if hide_collections is not None else False,
        moved_locked=bool(moved_locked) if moved_locked is not None else False,
        ui_style=None if ui_style is None else str(ui_style),
    )


def _credential_id(value: str) -> str:
    """감사용 비가역 식별자: SHA-256 hex 앞 16자. 토큰 값 자체는 남기지 않는다."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _clear_account_credentials(conn: sqlite3.Connection, account_id: int) -> None:
    for tbl in ("auth_sessions", "oauth_codes", "oauth_tokens", "oauth_auth_requests", "oauth_pending_requests", "oauth_device_codes"):
        try:
            conn.execute(f"DELETE FROM {tbl} WHERE account_id=?", (account_id,))
        except sqlite3.OperationalError:
            pass


def _detect_data_dir(conn: sqlite3.Connection) -> Path | None:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        if row and row[2]:
            return Path(row[2]).parent
    except Exception:
        pass
    return None


def _gc_account_disk_artifacts(conn: sqlite3.Connection, account_id: int, data_dir: Path | str | None = None) -> dict[str, int]:
    """타 테마에서 참조하지 않는 해당 계정의 디스크 산출물(artifacts, raw files, images 등) 정리."""
    stats = {"artifacts": 0, "images": 0, "attachments": 0, "files": 0, "bundles": 0}
    ddir = Path(data_dir) if data_dir is not None else _detect_data_dir(conn)

    owned_rows = conn.execute("SELECT id FROM knowledge_bases WHERE account_id=?", (account_id,)).fetchall()
    owned_kb_ids = [int(r[0]) for r in owned_rows]

    if owned_kb_ids:
        ph_owned = ",".join("?" for _ in owned_kb_ids)
        owned_docs = {r[0] for r in conn.execute(f"SELECT id FROM documents WHERE kb_id IN ({ph_owned})", owned_kb_ids).fetchall()}
        other_docs = {r[0] for r in conn.execute(f"SELECT id FROM documents WHERE kb_id NOT IN ({ph_owned})", owned_kb_ids).fetchall()}
        orphan_docs = owned_docs - other_docs

        owned_files = {r[0] for r in conn.execute(f"SELECT file_ref FROM raw_inbox WHERE kb_id IN ({ph_owned}) AND file_ref IS NOT NULL AND trim(file_ref) != ''", owned_kb_ids).fetchall()}
        other_files = {r[0] for r in conn.execute(f"SELECT file_ref FROM raw_inbox WHERE kb_id NOT IN ({ph_owned}) AND file_ref IS NOT NULL AND trim(file_ref) != ''", owned_kb_ids).fetchall()}
        orphan_files = owned_files - other_files

        if ddir is not None and ddir.exists():
            for did in orphan_docs:
                for art in (ddir / "raw" / "artifacts" / f"{did}.txt.zst", ddir / "raw" / "artifacts" / f"{did}.txt.gz"):
                    if art.exists():
                        art.unlink(missing_ok=True)
                        stats["artifacts"] += 1
                img_dir = ddir / "images"
                if img_dir.exists():
                    for img in img_dir.glob(f"{did}_*"):
                        if img.is_file():
                            img.unlink(missing_ok=True)
                            stats["images"] += 1
                att_dir = ddir / "raw" / "attachments" / did
                if att_dir.exists():
                    shutil.rmtree(att_dir, ignore_errors=True)
                    stats["attachments"] += 1
                # A file of the old flat presentation layout that the start of the server did not move.
                for pres_file in (ddir / "presentations" / f"{did}.html", ddir / "presentations" / f"{did}.adoc"):
                    if pres_file.is_file():
                        pres_file.unlink(missing_ok=True)
            for tid in owned_kb_ids:
                # The presentation files of each knowledge base are in presentations/<kb_id> (security review PATH-1).
                kb_pres_dir = ddir / "presentations" / str(int(tid))
                if kb_pres_dir.is_dir():
                    shutil.rmtree(kb_pres_dir, ignore_errors=True)

            for fref in orphan_files:
                fpath = Path(fref) if Path(fref).is_absolute() else (ddir / fref)
                if fpath.is_file():
                    fpath.unlink(missing_ok=True)
                    stats["files"] += 1

            bundles_dir = ddir / "graph_bundles"
            registry_dir = bundles_dir / ".registry"
            if registry_dir.exists():
                for reg_file in registry_dir.glob("*.json"):
                    try:
                        data = json.loads(reg_file.read_text(encoding="utf-8"))
                        if data.get("kb_id") in owned_kb_ids:
                            filename = data.get("filename")
                            if filename and (bundles_dir / filename).exists():
                                (bundles_dir / filename).unlink(missing_ok=True)
                            reg_file.unlink(missing_ok=True)
                            stats["bundles"] += 1
                    except Exception:
                        pass

        for tid in owned_kb_ids:
            dbm.reset_graph(conn, kb_id=tid)
            for tbl in (
                "documents", "document_snapshots", "document_presentations", "document_renditions", "raw_inbox",
                "extractions", "proposals", "jobs", "refresh_queue", "expand_queue", "same_subject_shadow",
                "purged_tombstones", "syndication_dispatches",
                *dbm.V20_RETIRED_SYNDICATION_TABLES,
            ):
                try:
                    conn.execute(f"DELETE FROM {tbl} WHERE kb_id=?", (tid,))
                except sqlite3.OperationalError:
                    pass
            try:
                permalinks.mark_kb_gone(conn, tid)
            except sqlite3.OperationalError:
                pass
            conn.execute("DELETE FROM knowledge_bases WHERE id=?", (tid,))

    try:
        conn.execute("DELETE FROM public_directory_counters WHERE account_id=?", (account_id,))
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("DELETE FROM pair_review_verdicts WHERE account_id=?", (account_id,))
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("DELETE FROM alias_correction_verdicts WHERE account_id=?", (account_id,))
    except sqlite3.OperationalError:
        pass

    try:
        rows = conn.execute("SELECT store_key FROM federation_profile_media WHERE account_id=?", (account_id,)).fetchall()
        if ddir is not None and ddir.exists():
            for (store_key,) in rows:
                target = (ddir / "media" / str(store_key)).resolve()
                media_root = (ddir / "media").resolve()
                if target.is_relative_to(media_root) and target.is_file():
                    target.unlink(missing_ok=True)
        conn.execute("DELETE FROM federation_profile_media WHERE account_id=?", (account_id,))
        conn.execute("UPDATE accounts SET avatar_media_key=NULL, header_media_key=NULL, profile_fields_json='[]' WHERE id=?", (account_id,))
    except sqlite3.OperationalError:
        pass

    return stats


class AccountStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # --- 조회 -------------------------------------------------------------
    def get(self, account_id: int) -> Account:
        """없으면 ``AccountNotFound``."""
        row = self.conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE id=?", (account_id,)
        ).fetchone()
        if row is None:
            raise AccountNotFound(account_id)
        return _row_to_account(row)

    def find_by_username(self, username: str) -> Account | None:
        """Find an account by exact case-insensitive ASCII username."""
        norm = _normalize_lookup(username)
        if norm is None:
            return None
        row = self.conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE lower(username)=?", (norm,)
        ).fetchone()
        return None if row is None else _row_to_account(row)

    def admin(self) -> Account:
        """관리자 계정(``role='admin'``). 없으면 ``AccountNotFound``(이관이 안 된 DB)."""
        row = self.conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE role='admin'"
        ).fetchone()
        if row is None:
            raise AccountNotFound("admin")
        return _row_to_account(row)

    def list_accounts(self) -> list[Account]:
        """``id`` 오름차순."""
        rows = self.conn.execute(f"SELECT {_ACCOUNT_COLUMNS} FROM accounts ORDER BY id").fetchall()
        return [_row_to_account(r) for r in rows]

    def find_by_public_id(self, public_id: int) -> Account | None:
        row = self.conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE public_id=?", (public_id,)
        ).fetchone()
        return None if row is None else _row_to_account(row)

    def find_by_portable_did(self, portable_did: str) -> Account | None:
        """Look up an account by its FEP-ef61 ``portable_did``."""
        row = self.conn.execute(
            f"SELECT {_ACCOUNT_COLUMNS} FROM accounts WHERE portable_did=?", (portable_did,)
        ).fetchone()
        return None if row is None else _row_to_account(row)

    def set_portable_identity(
        self,
        account_id: int,
        *,
        portable_did: str | None | object = _PORTABLE_UNSET,
        portable_actor_path: str | None | object = _PORTABLE_UNSET,
        gateways: tuple[str, ...] | list[str] | object = _PORTABLE_UNSET,
        aliases: tuple[str, ...] | list[str] | object = _PORTABLE_UNSET,
        moved_to_iri: str | None | object = _PORTABLE_UNSET,
        moved_locked: bool | object = _PORTABLE_UNSET,
        touch_updated_at: bool = False,
        now: float | None = None,
    ) -> Account:
        """Set FEP-ef61/FEP-fe34 portable identity fields on an account."""
        assignments: list[str] = []
        params: list[Any] = []
        if portable_did is not _PORTABLE_UNSET:
            assignments.append("portable_did=?")
            params.append(None if portable_did is None else str(portable_did))
        if portable_actor_path is not _PORTABLE_UNSET:
            assignments.append("portable_actor_path=?")
            params.append(None if portable_actor_path is None else str(portable_actor_path))
        if gateways is not _PORTABLE_UNSET:
            cleaned_gateways = [str(item).strip() for item in gateways if isinstance(item, str) and item.strip()] if isinstance(gateways, (list, tuple)) else []
            assignments.append("portable_gateways_json=?")
            # The column is NOT NULL with the default '[]': an empty list is stored as '[]'.
            params.append(json.dumps(list(dict.fromkeys(cleaned_gateways))))
        if aliases is not _PORTABLE_UNSET:
            cleaned_aliases = [str(item).strip() for item in aliases if isinstance(item, str) and item.strip()] if isinstance(aliases, (list, tuple)) else []
            assignments.append("aliases_json=?")
            params.append(json.dumps(list(dict.fromkeys(cleaned_aliases))))
        if moved_to_iri is not _PORTABLE_UNSET:
            assignments.append("moved_to_iri=?")
            params.append(None if moved_to_iri is None else str(moved_to_iri))
        if moved_locked is not _PORTABLE_UNSET:
            assignments.append("moved_locked=?")
            params.append(1 if moved_locked else 0)
        if not assignments:
            return self.get(account_id)
        if touch_updated_at:
            assignments.append("updated_at=?")
            params.append(time.time() if now is None else now)
        params.append(account_id)
        cur = self.conn.execute(f"UPDATE accounts SET {', '.join(assignments)} WHERE id=?", tuple(params))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def usernames_by_ids(self, account_ids: list[int] | set[int] | tuple[int, ...]) -> dict[int, str | None]:
        """Batch-resolve ``account_id -> username`` for existing accounts without raising on missing IDs."""
        unique_ids = sorted({int(aid) for aid in account_ids})
        if not unique_ids:
            return {}
        placeholders = ",".join("?" for _ in unique_ids)
        rows = self.conn.execute(f"SELECT id, username FROM accounts WHERE id IN ({placeholders})", unique_ids).fetchall()
        return {int(r[0]): (None if r[1] is None else str(r[1])) for r in rows}

    def retired_usernames_by_account_ids(self, account_ids: list[int] | set[int] | tuple[int, ...]) -> dict[int, str]:
        """Batch-resolve ``account_id -> most recent retired username`` from ``username_tombstones``."""
        unique_ids = sorted({int(aid) for aid in account_ids})
        if not unique_ids:
            return {}
        placeholders = ",".join("?" for _ in unique_ids)
        rows = self.conn.execute(f"SELECT account_id, username FROM username_tombstones WHERE account_id IN ({placeholders}) ORDER BY retired_at DESC, username DESC", unique_ids).fetchall()
        retired: dict[int, str] = {}
        for row in rows:
            aid = int(row[0])
            if aid not in retired and row[1] is not None:
                retired[aid] = str(row[1])
        return retired

    def account_refs_by_ids(self, account_ids: list[int] | set[int] | tuple[int, ...]) -> dict[int, dict[str, Any]]:
        """Batch-resolve summary references for accounts including retired username fallback when purged."""
        unique_ids = sorted({int(aid) for aid in account_ids})
        if not unique_ids:
            return {}
        placeholders = ",".join("?" for _ in unique_ids)
        rows = self.conn.execute(f"SELECT id, public_id, username, display_name, status, role FROM accounts WHERE id IN ({placeholders})", unique_ids).fetchall()
        missing_name_ids = [int(r["id"]) for r in rows if r["username"] is None]
        retired_names = self.retired_usernames_by_account_ids(missing_name_ids)
        refs: dict[int, dict[str, Any]] = {}
        for row in rows:
            aid = int(row["id"])
            uname = None if row["username"] is None else str(row["username"])
            refs[aid] = {
                "id": aid,
                "public_id": str(row["public_id"]),
                "username": uname,
                "retired_username": retired_names.get(aid) if uname is None else None,
                "display_name": str(row["display_name"] or ""),
                "status": str(row["status"]),
                "role": str(row["role"]),
            }
        return refs

    def is_username_retired(self, username: str, *, now: float | None = None) -> bool:
        """Return True when the username has an active hold in ``username_tombstones``."""
        norm = _normalize_lookup(username)
        if norm is None:
            return False
        when = time.time() if now is None else now
        row = self.conn.execute(
            "SELECT 1 FROM username_tombstones WHERE lower(username)=? AND released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?)",
            (norm, when),
        ).fetchone()
        return row is not None

    def release_expired_tombstone(self, norm_username: str, *, when: float, released_by: int | None = None) -> None:
        """Mark expired rename tombstones for ``norm_username`` as released."""
        self.conn.execute(
            "UPDATE username_tombstones SET released_at=?, released_by=?, was_public=0 WHERE lower(username)=? AND released_at IS NULL AND reusable_after IS NOT NULL AND reusable_after <= ?",
            (when, released_by, norm_username, when),
        )

    # --- 서버 설정 ------------------------------------------------------
    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_setting(self, key: str, value: str, *, updated_by: int | None) -> None:
        self.conn.execute(
            "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, "
            "updated_by=excluded.updated_by",
            (key, value, time.time(), updated_by),
        )
        self.conn.commit()

    def server_mode(self) -> ServerMode:
        """``server_settings.mode``. 행이 없으면 ``"single"``. 알 수 없는 값이면 ``RuntimeError``(C1)."""
        raw = self.get_setting("mode")
        if raw is None:
            return "single"
        if raw not in SERVER_MODES:
            raise RuntimeError(f"server_settings.mode has an unknown value: {raw!r}")
        return raw  # type: ignore[return-value]  # SERVER_MODES가 걸렀다

    def member_invites_enabled(self) -> bool:
        """Return whether non-admin members may issue invite codes. Defaults to False when absent; unknown stored values raise RuntimeError (C1)."""
        raw = self.get_setting(MEMBER_INVITES_SETTING_KEY)
        if raw is None:
            return False
        norm = raw.strip().lower()
        if norm in _MEMBER_INVITES_TRUE_VALUES:
            return True
        if norm in _MEMBER_INVITES_FALSE_VALUES:
            return False
        raise RuntimeError(f"server_settings.{MEMBER_INVITES_SETTING_KEY} has an unknown value: {raw!r}")

    def set_member_invites_enabled(self, enabled: bool, *, updated_by: int) -> None:
        """Record whether non-admin members may issue invite codes."""
        if not isinstance(enabled, bool):
            raise ValueError("member_invites_enabled must be a bool")
        self.set_setting(MEMBER_INVITES_SETTING_KEY, "1" if enabled else "0", updated_by=updated_by)

    def set_server_mode(self, mode: ServerMode, *, updated_by: int) -> None:
        """모드를 기록한다. 전환 조건(§4.2 준비 검사·멤버 없음)은 호출자(``accounts_routes``)가 먼저 판정한다."""
        raise NotImplementedError  # P2 L2-f

    def id_salt(self) -> bytes:
        """``server_settings.id_salt``(hex). 없으면 ``RuntimeError``(이관 누락, C1)."""
        raw = self.get_setting("id_salt")
        if raw is None:
            raise RuntimeError("server_settings.id_salt is missing (schema v15 migration not applied)")
        try:
            salt = bytes.fromhex(raw)
        except ValueError as exc:
            raise RuntimeError("server_settings.id_salt is not valid hex") from exc
        if not salt:
            raise RuntimeError("server_settings.id_salt is empty")
        return salt

    # --- 변경 -------------------------------------------------------------
    def complete_setup(
        self,
        account_id: int,
        *,
        username: str,
        display_name: str,
        now: float | None = None,
    ) -> Account:
        """최초 관리자 설정(§8.4-5). ``status='setup_required'``인 관리자만 ``active``로 바꾼다.

        ``username``은 `accounts.username_policy.validate_username`을 이미 통과한 값이어야 한다. 퇴역 이름이면 ``UsernameRejected("retired")``, 다른 계정이 쓰면 ``UsernameRejected("taken")``. 상태가 맞지 않으면 ``AccountStateError``. 한 번의 조건부 UPDATE로 처리해 동시 요청 중 하나만 성공한다.
        """
        when = time.time() if now is None else now
        current = self.get(account_id)
        self._require_setup_pending(current)
        norm_name = username_policy.normalize_username(username)
        if self.is_username_retired(norm_name, now=when):
            raise UsernameRejected("retired")
        taken = self.find_by_username(norm_name)
        if taken is not None and taken.id != account_id:
            raise UsernameRejected("taken")
        self.release_expired_tombstone(norm_name, when=when, released_by=account_id)
        try:
            # Put role, status, null username, and active tombstone checks in WHERE so only one concurrent setup wins.
            cur = self.conn.execute(
                "UPDATE accounts SET username=?, display_name=?, status='active', activated_at=?, updated_at=? "
                "WHERE id=? AND role='admin' AND status='setup_required' AND username IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM username_tombstones WHERE lower(username)=? AND released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?))",
                (username, display_name, when, when, account_id, norm_name, when),
            )
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            if is_username_unique_violation(exc):
                raise UsernameRejected("taken") from exc
            raise
        if cur.rowcount != 1:
            self.conn.rollback()
            # Re-read the account and tombstones to report the exact reason if a concurrent request changed state.
            self._require_setup_pending(self.get(account_id))
            if self.is_username_retired(norm_name, now=when):
                raise UsernameRejected("retired")
            raise AccountStateError(f"account {account_id}: setup could not be completed")
        self.conn.commit()
        return self.get(account_id)

    @staticmethod
    def _require_setup_pending(account: Account) -> None:
        if account.role != "admin" or account.status != "setup_required" or account.username is not None:
            raise AccountStateError(
                f"account {account.id}: complete_setup needs an admin in setup_required "
                f"(role={account.role}, status={account.status})"
            )

    def update_display_name(self, account_id: int, display_name: str, *, now: float | None = None) -> Account:
        when = time.time() if now is None else now
        before = self.conn.execute("SELECT display_name FROM accounts WHERE id=?", (account_id,)).fetchone()
        cur = self.conn.execute(
            "UPDATE accounts SET display_name=?, updated_at=? WHERE id=?",
            (display_name, when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        # 연합 액터의 이름이 바뀌면 팔로워에게 Update(Person)을 보낸다(Fedify 사이드카 설계 §8.1). 이름 변경과 같은 트랜잭션이다.
        if before is not None and str(before[0]) != display_name:
            row = self.conn.execute("SELECT status, profile_public, username FROM accounts WHERE id=?", (account_id,)).fetchone()
            if row["status"] == "active" and row["username"]:
                from . import federation as federation_store

                federation_store.add_outbox_task(self.conn, account_id=account_id, kind="update_actor", object_public_id=None, now=when)
        self.conn.commit()
        return self.get(account_id)

    def update_summary(self, account_id: int, summary: str, *, now: float | None = None) -> Account:
        """Update ``accounts.summary`` (plain-text bio) and queue ``update_actor`` for active actors when changed."""
        when = time.time() if now is None else now
        before = self.conn.execute("SELECT summary, status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
        if before is None:
            raise AccountNotFound(account_id)
        cur = self.conn.execute(
            "UPDATE accounts SET summary=?, updated_at=? WHERE id=?",
            (summary, when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        if str(before["summary"] or "") != summary and before["status"] == "active" and before["username"]:
            from . import federation as federation_store

            federation_store.add_outbox_task(self.conn, account_id=account_id, kind="update_actor", object_public_id=None, now=when)
        self.conn.commit()
        return self.get(account_id)

    def update_profile_public(self, account_id: int, profile_public: int | bool, *, now: float | None = None) -> Account:
        when = time.time() if now is None else now
        value = 1 if profile_public else 0
        before = self.conn.execute("SELECT status, profile_public, username FROM accounts WHERE id=?", (account_id,)).fetchone()
        cur = self.conn.execute(
            "UPDATE accounts SET profile_public=?, updated_at=? WHERE id=?",
            (value, when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        # Decision GD7: ``profile_public`` sets ``discoverable`` on the actor document, so a change on an active actor queues ``update_actor`` in the same transaction.
        if before is not None and int(before["profile_public"]) != value and before["status"] == "active" and before["username"]:
            from . import federation as federation_store

            federation_store.add_outbox_task(self.conn, account_id=account_id, kind="update_actor", object_public_id=None, now=when)
        self.conn.commit()
        return self.get(account_id)

    def _queue_actor_update_if_active(self, account_id: int, *, now: float) -> None:
        row = self.conn.execute("SELECT status, username FROM accounts WHERE id=?", (account_id,)).fetchone()
        if row is not None and row["status"] == "active" and row["username"]:
            from . import federation as federation_store

            federation_store.add_outbox_task(self.conn, account_id=account_id, kind="update_actor", object_public_id=None, now=now)

    def update_profile_fields(self, account_id: int, fields: list[dict[str, str]], *, now: float | None = None) -> Account:
        """Persist PropertyValue profile fields (max 4) and enqueue update_actor when changed for an active actor."""
        when = time.time() if now is None else now
        encoded = json.dumps(fields, ensure_ascii=False)
        before = self.conn.execute("SELECT profile_fields_json FROM accounts WHERE id=?", (account_id,)).fetchone()
        if before is None:
            raise AccountNotFound(account_id)
        self.conn.execute("UPDATE accounts SET profile_fields_json=?, updated_at=? WHERE id=?", (encoded, when, account_id))
        if str(before[0] or "[]") != encoded:
            self._queue_actor_update_if_active(account_id, now=when)
        self.conn.commit()
        return self.get(account_id)

    def update_indexable(self, account_id: int, value: bool, *, now: float | None = None) -> Account:
        """Persist Person.indexable flag and enqueue update_actor when changed for an active actor."""
        if not isinstance(value, bool):
            raise ValueError("invalid_indexable")
        when = time.time() if now is None else now
        flag = 1 if value else 0
        before = self.conn.execute("SELECT indexable FROM accounts WHERE id=?", (account_id,)).fetchone()
        if before is None:
            raise AccountNotFound(account_id)
        self.conn.execute("UPDATE accounts SET indexable=?, updated_at=? WHERE id=?", (flag, when, account_id))
        if int(before[0]) != flag:
            self._queue_actor_update_if_active(account_id, now=when)
        self.conn.commit()
        return self.get(account_id)

    def update_hide_collections(self, account_id: int, value: bool, *, now: float | None = None) -> Account:
        """Persist whether follower and following lists are hidden from visitors."""
        if not isinstance(value, bool):
            raise ValueError("invalid_hide_collections")
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET hide_collections=?, updated_at=? WHERE id=?", (1 if value else 0, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_personal_source_public(self, account_id: int, value: bool, *, now: float | None = None) -> Account:
        """Set whether a reader other than the account sees the sources of the documents of its personal knowledge base (v37). Only ``True`` or ``False`` (C1)."""
        if not isinstance(value, bool):
            raise ValueError("invalid_personal_source_public")
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET personal_source_public=?, updated_at=? WHERE id=?", (1 if value else 0, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_preferred_languages(self, account_id: int, languages: list[Any] | tuple[Any, ...] | None, *, now: float | None = None) -> Account:
        """Set the own list of the account (``normalize_languages``), or None: the account follows the server default language. A list that is not valid raises ``InvalidLanguages`` and writes nothing (C1)."""
        value = None if languages is None else to_stored(normalize_languages(languages))
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET preferred_languages=?, updated_at=? WHERE id=?", (value, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_time_zone(self, account_id: int, name: str | None, *, now: float | None = None) -> Account:
        """Set the selected time zone of the account (v61). ``None`` stores NULL (automatic). A name that ``valid_zone_name`` refuses raises ``ValueError("invalid_time_zone")`` and writes nothing (C1)."""
        value = None
        if name is not None:
            value = valid_zone_name(name)
            if value is None:
                raise ValueError("invalid_time_zone")
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET time_zone=?, updated_at=? WHERE id=?", (value, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_time_zone_seen(self, account_id: int, name: str) -> Account:
        """Set the time zone that a browser of the account reported last (v61). A name that ``valid_zone_name`` refuses raises ``ValueError("invalid_time_zone")`` and writes nothing. A report is not a change of the person, thus ``updated_at`` does not change."""
        value = valid_zone_name(name)
        if value is None:
            raise ValueError("invalid_time_zone")
        cur = self.conn.execute("UPDATE accounts SET time_zone_seen=? WHERE id=?", (value, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_ui_style(self, account_id: int, style_id: str | None, *, now: float | None = None) -> Account:
        """Set ``accounts.ui_style`` (v98). ``None`` stores NULL (follow server default). Raises ``InvalidUIStyle`` on invalid or unknown style IDs."""
        value = normalize_ui_style_id(style_id, allow_none=True)
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET ui_style=?, updated_at=? WHERE id=?", (value, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def update_entity_language(self, account_id: int, entity_language: str | None, *, now: float | None = None) -> Account:
        """Set the entity language. ``None`` and ``""`` store NULL (the stored main labels). A value that is not an exact supported code raises ``ValueError("invalid_entity_language")`` and writes nothing (C1)."""
        value = parse_entity_language(entity_language)
        when = time.time() if now is None else now
        cur = self.conn.execute("UPDATE accounts SET entity_language=?, updated_at=? WHERE id=?", (value, when, account_id))
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountNotFound(account_id)
        self.conn.commit()
        return self.get(account_id)

    def suspend(self, account_id: int, *, now: float | None = None) -> Account:
        """active 계정을 suspended 상태로 전이하고 모든 자격증명을 즉시 정리한다."""
        when = time.time() if now is None else now
        current = self.get(account_id)
        if current.role == "admin":
            raise AccountStateError("admin account cannot be suspended")
        if current.status != "active":
            raise AccountStateError(f"account {account_id}: cannot suspend from status {current.status!r}")
        _clear_account_credentials(self.conn, account_id)
        cur = self.conn.execute(
            "UPDATE accounts SET status='suspended', updated_at=? WHERE id=? AND status='active'",
            (when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountStateError(f"account {account_id}: could not transition to suspended")
        self.conn.commit()
        return self.get(account_id)

    def resume(self, account_id: int, *, now: float | None = None) -> Account:
        """suspended 계정을 active 상태로 복원한다."""
        when = time.time() if now is None else now
        current = self.get(account_id)
        if current.status != "suspended":
            raise AccountStateError(f"account {account_id}: cannot resume from status {current.status!r}")
        cur = self.conn.execute(
            "UPDATE accounts SET status='active', updated_at=? WHERE id=? AND status='suspended'",
            (when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountStateError(f"account {account_id}: could not transition to active")
        self.conn.commit()
        return self.get(account_id)

    def schedule_delete(self, account_id: int, *, delete_after: float | None = None, now: float | None = None) -> Account:
        """active 또는 suspended 계정을 deleting 상태로 전이하고 7일 유예를 부여하며 자격증명을 즉시 정리한다."""
        when = time.time() if now is None else now
        current = self.get(account_id)
        if current.role == "admin":
            raise AccountStateError("admin account cannot be deleted")
        if current.status not in ("active", "suspended"):
            raise AccountStateError(f"account {account_id}: cannot schedule deletion from status {current.status!r}")
        target_delete_after = (when + 7 * 86400.0) if delete_after is None else float(delete_after)
        _clear_account_credentials(self.conn, account_id)
        cur = self.conn.execute(
            "UPDATE accounts SET status='deleting', delete_after=?, updated_at=? WHERE id=? AND status IN ('active', 'suspended')",
            (target_delete_after, when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountStateError(f"account {account_id}: could not schedule deletion")
        self.conn.commit()
        return self.get(account_id)

    def cancel_delete(self, account_id: int, *, now: float | None = None) -> Account:
        """deleting 상태의 계정 삭제 예약을 취소하고 active로 복원한다."""
        when = time.time() if now is None else now
        current = self.get(account_id)
        if current.status != "deleting":
            raise AccountStateError(f"account {account_id}: cannot cancel deletion from status {current.status!r}")
        cur = self.conn.execute(
            "UPDATE accounts SET status='active', delete_after=NULL, updated_at=? WHERE id=? AND status='deleting'",
            (when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountStateError(f"account {account_id}: could not cancel deletion")
        self.conn.commit()
        return self.get(account_id)

    def purge(self, account_id: int, *, data_dir: Path | str | None = None, now: float | None = None, skip_federated_delete: bool = False, delete_activity_records: bool = False) -> Account:
        """계정을 완전히 삭제(purged) 처리하고, tombstones 등록, 자격증명 및 디스크 산출물을 정리한다.

        연합(Fedify 사이드카 설계 §8.1): 액터였던 계정은 액터 tombstone을 남기고, 팔로워가 있으면 ``delete_actor`` 작업을 같은 트랜잭션에서 만든다. ``skip_federated_delete``는 그 작업을 만들지 않는다.
        """
        when = time.time() if now is None else now
        current = self.get(account_id)
        if current.role == "admin":
            raise AccountStateError("admin account cannot be purged")
        if current.status not in ("deleting", "suspended", "active"):
            raise AccountStateError(f"account {account_id}: cannot purge from status {current.status!r}")

        _clear_account_credentials(self.conn, account_id)

        if current.username:
            retired_norm = username_policy.normalize_username(current.username)
            self.conn.execute(
                "INSERT INTO username_tombstones (username, account_id, was_public, retired_at, released_at, released_by, reusable_after) "
                "VALUES (?, ?, ?, ?, NULL, NULL, NULL) "
                "ON CONFLICT(username) DO UPDATE SET "
                "account_id=excluded.account_id, was_public=excluded.was_public, retired_at=excluded.retired_at, "
                "released_at=NULL, released_by=NULL, reusable_after=NULL",
                (retired_norm, current.id, 1, when),
            )

        # 테마 삭제(아래)가 federation_objects 행을 연쇄 삭제하기 전에 tombstone을 남긴다.
        from . import federation as federation_store

        was_actor = bool(current.username)
        federation_store.purge_account_federation(self.conn, account_id=account_id, public_id=current.public_id, was_actor=was_actor, send_delete=not skip_federated_delete, now=when)
        # The +1 marks of the account (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.12 rule 14): an ``Undo`` for each mark of a rendition of another server, unless the purge does not inform other servers.
        from ..federation import plus_one_marks

        plus_one_marks.purge_account(self.conn, account_id=account_id, account_public_id=current.public_id, send_undo=was_actor and not skip_federated_delete, now=when)
        # The client data of the account (feeds, follows, reading settings, client outbox) is in client.db (DATA_STORE_LAYOUT_DESIGN.md, RD27). Documents stay (FEDERATION_REMOTE_READING_DESIGN.md Section 10 rule 5). No transaction crosses the files: client.db commits its own deletion.
        from . import client_db

        client_db.purge_account_of_claire_db(self.conn, account_id)

        # Shared knowledge bases (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 13.2): the contributions with the credit of the account stay without the credit (CT7, CT19); its pending contributions go with their hidden copies. ``delete_activity_records`` is the option of the purge confirmation.
        from . import kb_collab

        collab = kb_collab.purge_account(self.conn, account_id, delete_activity_records=delete_activity_records)
        # The federation of shared knowledge (KNOWLEDGE_FEDERATION_DESIGN.md Section 12): the grants that the account got are deleted, and its offers to other servers stay as records without the account or go with the option.
        from ..federation.knowledge import grants as kf_grants
        from ..federation.knowledge import offers as kf_offers

        kf_grants.purge_account(self.conn, account_id)
        kf_offers.purge_account(self.conn, account_id, delete_activity_records=delete_activity_records)
        for kb_id, document_id in collab["pending_copies"]:
            # A pending copy has a document row and an extraction, and no graph and no files.
            self.conn.execute("DELETE FROM extractions WHERE document_id=? AND kb_id=?", (document_id, kb_id))
            self.conn.execute("DELETE FROM documents WHERE id=? AND kb_id=? AND hidden=1", (document_id, kb_id))
        self.conn.execute("UPDATE knowledge_bases SET created_by_account_id=NULL WHERE created_by_account_id=?", (account_id,))
        from . import themes as themes_store

        for owned in self.conn.execute("SELECT id FROM knowledge_bases WHERE account_id=?", (account_id,)).fetchall():
            themes_store.delete_kb_rows(self.conn, int(owned[0]))

        _gc_account_disk_artifacts(self.conn, account_id, data_dir=data_dir)

        from . import actor_keys, auth_db, kb_cases

        revoked_slots = kb_cases.revoke_agents_for_purged_account(self.conn, account_id, now=when)
        if revoked_slots:
            ddir = Path(data_dir) if data_dir is not None else _detect_data_dir(self.conn)
            if ddir is not None:
                auth_path = auth_db.auth_db_path(ddir)
                if auth_path.is_file():
                    auth_conn = auth_db.connect_auth_db(auth_path)
                    try:
                        for slot in revoked_slots:
                            actor_keys.delete_agent_actor_keys(auth_conn, slot)
                    finally:
                        auth_conn.close()

        cur = self.conn.execute(
            "UPDATE accounts SET status='purged', delete_after=NULL, updated_at=? WHERE id=?",
            (when, account_id),
        )
        if cur.rowcount != 1:
            self.conn.rollback()
            raise AccountStateError(f"account {account_id}: could not purge")
        self.conn.commit()
        return self.get(account_id)

    def preview_release_username(
        self,
        username: str,
        *,
        auth_conn: sqlite3.Connection | None = None,
        data_dir: Path | str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Return preview data for releasing a retired username."""
        norm_name = _normalize_lookup(username.strip())
        if norm_name is None:
            raise LookupError(f"username {username!r} is not retired or already released")
        when = time.time() if now is None else now
        row = self.conn.execute(
            "SELECT username, account_id, was_public, retired_at, released_at, released_by, reusable_after "
            "FROM username_tombstones WHERE lower(username)=? AND released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?)",
            (norm_name, when),
        ).fetchone()
        if row is None:
            raise LookupError(f"username {username!r} is not retired or already released")

        account_id = int(row["account_id"])
        was_public = bool(row["was_public"])
        reusable_after = None if row["reusable_after"] is None else float(row["reusable_after"])
        acc_row = self.conn.execute("SELECT status FROM accounts WHERE id=?", (account_id,)).fetchone()
        is_purged_account = acc_row is None or str(acc_row["status"]) == "purged"

        reserved_invitations = 0
        if auth_conn is not None:
            try:
                inv_row = auth_conn.execute(
                    "SELECT COUNT(*) FROM invitations WHERE lower(reserved_username)=?",
                    (norm_name,),
                ).fetchone()
                if inv_row is not None:
                    reserved_invitations = int(inv_row[0])
            except sqlite3.OperationalError:
                pass

        public_directory_entries = 0
        residual_sessions = 0
        residual_oauth_tokens = 0
        if is_purged_account:
            try:
                p_row = self.conn.execute(
                    "SELECT COUNT(*) FROM public_directory_counters WHERE account_id=?",
                    (account_id,),
                ).fetchone()
                if p_row is not None:
                    public_directory_entries = int(p_row[0])
            except sqlite3.OperationalError:
                pass

            try:
                s_row = self.conn.execute("SELECT COUNT(*) FROM auth_sessions WHERE account_id=?", (account_id,)).fetchone()
                if s_row is not None:
                    residual_sessions = int(s_row[0])
            except sqlite3.OperationalError:
                pass

            try:
                o_row = self.conn.execute("SELECT COUNT(*) FROM oauth_tokens WHERE account_id=?", (account_id,)).fetchone()
                if o_row is not None:
                    residual_oauth_tokens = int(o_row[0])
            except sqlite3.OperationalError:
                pass

        return {
            "username": str(row["username"]),
            "account_id": account_id,
            "retired_at": float(row["retired_at"]),
            "reusable_after": reusable_after,
            "reason": "rename" if reusable_after is not None else "purge",
            "was_public": was_public,
            "has_410_marker": True,
            "reserved_invitations": reserved_invitations,
            "public_directory_entries": public_directory_entries,
            "residual_sessions": residual_sessions,
            "residual_oauth_tokens": residual_oauth_tokens,
        }

    def release_username(
        self,
        username: str,
        released_by: int,
        *,
        auth_conn: sqlite3.Connection | None = None,
        now: float | None = None,
    ) -> bool:
        """Release a retired username early and remove purged account leftovers."""
        when = time.time() if now is None else now
        norm_name = _normalize_lookup(username.strip())
        if norm_name is None:
            return False
        row = self.conn.execute(
            "SELECT account_id FROM username_tombstones WHERE lower(username)=? AND released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?)",
            (norm_name, when),
        ).fetchone()
        if row is None:
            return False

        account_id = int(row["account_id"])
        acc_row = self.conn.execute("SELECT status FROM accounts WHERE id=?", (account_id,)).fetchone()
        is_purged_account = acc_row is None or str(acc_row["status"]) == "purged"

        self.conn.execute(
            "UPDATE username_tombstones SET released_at=?, released_by=?, was_public=0 "
            "WHERE lower(username)=? AND released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?)",
            (when, released_by, norm_name, when),
        )

        if auth_conn is not None:
            try:
                auth_conn.execute(
                    "UPDATE invitations SET reserved_username=NULL WHERE lower(reserved_username)=?",
                    (norm_name,),
                )
                auth_conn.commit()
            except sqlite3.OperationalError:
                pass

        if is_purged_account:
            _clear_account_credentials(self.conn, account_id)
            self.conn.execute(
                "DELETE FROM accounts WHERE lower(username)=? AND status='purged'",
                (norm_name,),
            )

        self.conn.commit()
        return True

    def list_retired_usernames(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """Return active retired usernames where ``released_at`` is NULL and any hold has not expired."""
        when = time.time() if now is None else now
        rows = self.conn.execute(
            "SELECT username, account_id, was_public, retired_at, reusable_after "
            "FROM username_tombstones WHERE released_at IS NULL AND (reusable_after IS NULL OR reusable_after > ?) ORDER BY retired_at DESC",
            (when,),
        ).fetchall()
        return [
            {
                "username": str(r["username"]),
                "account_id": int(r["account_id"]),
                "was_public": bool(r["was_public"]),
                "retired_at": float(r["retired_at"]),
                "reusable_after": None if r["reusable_after"] is None else float(r["reusable_after"]),
                "reason": "rename" if r["reusable_after"] is not None else "purge",
            }
            for r in rows
        ]

    def validate_username(
        self,
        username: str,
        *,
        account_id: int | None = None,
        server_reserved: frozenset[str] = frozenset(),
        now: float | None = None,
    ) -> str:
        """Validate username syntax, reserved words, server labels, retirement, and uniqueness."""
        display_name = username_policy.validate_username(username, server_reserved=server_reserved)
        norm_name = username_policy.normalize_username(display_name)
        if self.is_username_retired(norm_name, now=now):
            raise UsernameRejected("retired")
        taken = self.find_by_username(norm_name)
        if taken is not None and (account_id is None or taken.id != account_id):
            raise UsernameRejected("taken")
        return display_name

    def change_username(
        self,
        account_id: int,
        new_username: str,
        *,
        server_reserved: frozenset[str] = frozenset(),
        now: float | None = None,
    ) -> UsernameChangeResult:
        """Change an active account username, apply a 7-day hold for full renames, and queue federation updates."""
        display_name = username_policy.validate_username(new_username, server_reserved=server_reserved)
        new_norm = username_policy.normalize_username(display_name)
        started_tx = not self.conn.in_transaction
        if started_tx:
            self.conn.execute("BEGIN IMMEDIATE")
        try:
            current = self.get(account_id)
            if current.status != "active" or current.username is None:
                raise AccountStateError(f"account {account_id}: username can only be changed when active and initialized")
            when = max(time.time(), current.updated_at + 0.001) if now is None else float(now)
            if display_name == current.username:
                if started_tx:
                    self.conn.commit()
                return UsernameChangeResult(
                    account=current,
                    previous_username=current.username,
                    changed=False,
                    case_only=True,
                    retired_until=None,
                    federation_update_queued=False,
                )
            old_norm = username_policy.normalize_username(current.username)
            case_only = new_norm == old_norm
            retired_until: float | None = None
            if not case_only:
                if self.is_username_retired(new_norm, now=when):
                    raise UsernameRejected("retired")
                taken = self.find_by_username(new_norm)
                if taken is not None and taken.id != account_id:
                    raise UsernameRejected("taken")
                self.release_expired_tombstone(new_norm, when=when, released_by=account_id)
                retired_until = when + USERNAME_RENAME_HOLD_SECONDS
                self.conn.execute(
                    "INSERT INTO username_tombstones (username, account_id, was_public, retired_at, released_at, released_by, reusable_after) "
                    "VALUES (?, ?, ?, ?, NULL, NULL, ?) "
                    "ON CONFLICT(username) DO UPDATE SET "
                    "account_id=excluded.account_id, was_public=excluded.was_public, retired_at=excluded.retired_at, "
                    "released_at=NULL, released_by=NULL, reusable_after=excluded.reusable_after",
                    (old_norm, account_id, 1, when, retired_until),
                )
            try:
                cur = self.conn.execute(
                    "UPDATE accounts SET username=?, updated_at=? WHERE id=? AND status='active'",
                    (display_name, when, account_id),
                )
            except sqlite3.IntegrityError as exc:
                if is_username_unique_violation(exc):
                    raise UsernameRejected("taken") from exc
                raise
            if cur.rowcount != 1:
                raise AccountStateError(f"account {account_id}: could not update username")
            federation_update_queued = False
            # The account is an actor with each state of its profile (decision GD5): its followers get the new name.
            if current.username:
                from . import federation as federation_store

                federation_store.add_outbox_task(self.conn, account_id=account_id, kind="update_actor", object_public_id=None, now=when)
                federation_update_queued = True
            updated = self.get(account_id)
            if started_tx:
                self.conn.commit()
            return UsernameChangeResult(
                account=updated,
                previous_username=current.username,
                changed=True,
                case_only=case_only,
                retired_until=retired_until,
                federation_update_queued=federation_update_queued,
            )
        except BaseException:
            if started_tx and self.conn.in_transaction:
                self.conn.rollback()
            raise

    def create_member(
        self,
        *,
        username: str,
        display_name: str = "",
        profile_public: bool = False,
        now: float | None = None,
        server_reserved: frozenset[str] = frozenset(),
    ) -> Account:
        """Create a new active member account. Raise UsernameRejected if retired or taken."""
        when = time.time() if now is None else now
        display_name_val = self.validate_username(username, server_reserved=server_reserved, now=when)
        norm_name = username_policy.normalize_username(display_name_val)
        self.release_expired_tombstone(norm_name, when=when)
        salt = self.id_salt()

        def _insert(public_id: int) -> None:
            self.conn.execute(
                "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
                "VALUES (?, ?, 'member', 'active', ?, ?, ?, ?, ?)",
                (public_id, display_name_val, display_name, 1 if profile_public else 0, when, when, when),
            )

        try:
            ids.insert_with_timestamp_id(self.conn, table="accounts", column="public_id", salt=salt, insert=_insert)
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            if is_username_unique_violation(exc):
                raise UsernameRejected("taken") from exc
            raise
        self.conn.commit()
        created = self.find_by_username(norm_name)
        assert created is not None
        return created


# --- 자격증명 귀속 (auth_sessions, oauth_tokens) -------------------------------


def create_account_session(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    scope: str = "owner",
    replace_token: str | None = None,
    now: float | None = None,
    ttl_seconds: float | None = None,
    max_age_seconds: float | None = None,
) -> str:
    """사람이 방금 인증한 세션을 새로 발급한다(로그인, /setup 확정). ``authenticated_at=now``.

    ``replace_token``이 있으면 그 세션을 지운다(세션 고정 방지, §8.4-5). 기존 ``create_session``과 달리 같은 scope의 **다른 계정** 세션은 건드리지 않는다.

    ``max_age_seconds`` is the fixed maximum age of the session (a sign-in through an external IdP, completion design XA5): ``max_expires_at = now + max_age_seconds``, and the sliding renewal does not go past it. None means no maximum other than ``dbm.SESSION_ABSOLUTE_MAX_AGE``. The row keeps only ``dbm.hash_session_token`` of the returned token, as ``session_token`` and as ``nonce`` (v89); the ``nonce`` stays the same when the token rotates (``session_nonce`` gives it).
    """
    if scope not in SESSION_SCOPES:
        raise ValueError(f"unknown session scope: {scope!r}")
    if conn.execute("SELECT 1 FROM accounts WHERE id=?", (account_id,)).fetchone() is None:
        raise AccountNotFound(account_id)
    when = time.time() if now is None else now
    ttl = dbm.SESSION_TTL if ttl_seconds is None else float(ttl_seconds)
    max_expires_at = None if max_age_seconds is None else when + float(max_age_seconds)
    expires_at = min(when + ttl, when + dbm.SESSION_ABSOLUTE_MAX_AGE) if max_expires_at is None else min(when + ttl, max_expires_at)
    token = secrets.token_urlsafe(32)
    digest = dbm.hash_session_token(token)
    try:
        if replace_token:
            conn.execute("DELETE FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(replace_token),))
        conn.execute(
            "INSERT INTO auth_sessions (nonce, session_token, approved, created_at, expires_at, scope, account_id, authenticated_at, max_expires_at) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)",
            (digest, digest, when, expires_at, scope, account_id, when, max_expires_at),
        )
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return token


def validate_session_binding(
    conn: sqlite3.Connection,
    token: str,
    *,
    scopes: tuple[str, ...] = ("owner", "write", "readonly"),
    readonly: bool = False,
) -> CredentialBinding | None:
    """`store.db.validate_session_scope`와 같은 검증·슬라이딩 만료에 계정 귀속을 더한다.

    ``account_id``가 NULL인 행은 거부한다(v15 이관이 모두 채우므로 NULL은 결함이다, C1). 계정 상태는 여기서 보지 않는다. 호출자(`api.security`)가 ``AccountStore.get``으로 확인한다.
    """
    if not dbm.plausible_session_token(token) or not scopes:
        return None
    ph = ",".join("?" for _ in scopes)
    digest = dbm.hash_session_token(token)
    row = conn.execute(
        f"SELECT nonce, expires_at, scope, account_id, authenticated_at, max_expires_at, created_at FROM auth_sessions "
        f"WHERE session_token=? AND approved=1 AND scope IN ({ph})",
        (digest, *scopes),
    ).fetchone()
    now = time.time()
    if row is None or row["expires_at"] is None or row["expires_at"] < now:
        return None
    # The fixed maximum age of a session from an IdP sign-in ends it, whatever `expires_at` says: no writer of `expires_at` can pass the maximum.
    if row["max_expires_at"] is not None and row["max_expires_at"] < now:
        return None
    # The absolute maximum age of each session (v89, security review AUTH-4).
    if not dbm.session_within_absolute_age(row["created_at"], now):
        return None
    if row["account_id"] is None:
        return None
    ttl = dbm.SESSION_TTL
    current_expires = float(row["expires_at"])
    absolute_end = float(row["created_at"]) + dbm.SESSION_ABSOLUTE_MAX_AGE
    target_expires = min(now + ttl, absolute_end, float(row["max_expires_at"])) if row["max_expires_at"] is not None else min(now + ttl, absolute_end)
    if not readonly and current_expires < now + (ttl / 2) and target_expires > current_expires:
        # The renewal goes to min(now + SESSION_TTL, created_at + SESSION_ABSOLUTE_MAX_AGE, max_expires_at): no session lives past its absolute maximum age, and a session from an IdP sign-in ends at its fixed maximum age.
        conn.execute("UPDATE auth_sessions SET expires_at=? WHERE session_token=?", (target_expires, digest))
        conn.commit()
    authenticated_at = row["authenticated_at"]
    return CredentialBinding(
        scope=str(row["scope"]),
        account_id=int(row["account_id"]),
        authenticated_at=None if authenticated_at is None else float(authenticated_at),
        # nonce는 세션 행의 고정 키다. 교환·회전으로 session_token이 바뀌어도 같은 식별자가 남는다.
        credential_id=dbm.session_credential_id(str(row["nonce"])),
    )


def validate_oauth_binding(
    conn: sqlite3.Connection,
    token: str,
    *,
    expected_resource: str | None = None,
) -> CredentialBinding | None:
    """Validate an active OAuth access token by SHA-256 digest and return its account binding."""
    if not token or len(token) < 20:
        return None
    hashed_token = dbm.hash_oauth_secret(token)
    now = time.time()
    row = conn.execute(
        "SELECT COALESCE(NULLIF(granted_scope, ''), scope, 'readonly') AS effective_scope, account_id, resource, last_used_at "
        "FROM oauth_tokens WHERE token=? AND expires_at>=? AND rotated_at IS NULL AND revoked_at IS NULL",
        (hashed_token, now),
    ).fetchone()
    if row is None or row["account_id"] is None:
        return None
    stored_resource = row["resource"]
    if expected_resource is not None and stored_resource is not None and str(stored_resource) != str(expected_resource):
        return None
    last_used = row["last_used_at"]
    if last_used is None or (now - float(last_used)) >= 1.0:
        try:
            conn.execute("UPDATE oauth_tokens SET last_used_at=? WHERE token=?", (now, hashed_token))
            conn.commit()
        except sqlite3.OperationalError as exc:
            if "readonly" not in str(exc).lower():
                raise
    tokens = str(row["effective_scope"] or "readonly").split()
    normalized_scope = "write" if "write" in tokens else "readonly"
    return CredentialBinding(
        scope=normalized_scope,
        account_id=int(row["account_id"]),
        authenticated_at=None,
        credential_id=_credential_id(hashed_token),
    )


def mark_session_authenticated(conn: sqlite3.Connection, token: str, *, now: float | None = None) -> bool:
    """단계 인증(§8.5)을 다시 통과한 세션의 ``authenticated_at``을 갱신한다. 세션이 없으면 False."""
    if not dbm.plausible_session_token(token):
        return False
    when = time.time() if now is None else now
    cur = conn.execute(
        "UPDATE auth_sessions SET authenticated_at=? "
        "WHERE session_token=? AND approved=1 AND expires_at>=? AND account_id IS NOT NULL AND created_at + ? >= ?",
        (when, dbm.hash_session_token(token), when, dbm.SESSION_ABSOLUTE_MAX_AGE, when),
    )
    conn.commit()
    return cur.rowcount == 1


def session_nonce(conn: sqlite3.Connection, token: str) -> str | None:
    """The ``nonce`` of the session row of a token: the fixed key of the row (a digest, v89), which ``idp_sessions.session_nonce`` in auth.db holds. None when no row has the token."""
    if not dbm.plausible_session_token(token):
        return None
    row = conn.execute("SELECT nonce FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(token),)).fetchone()
    return None if row is None else str(row[0])


def delete_sessions_by_nonce(conn: sqlite3.Connection, nonces: list[str]) -> int:
    """Delete the session rows with these ``nonce`` values (a logout that the IdP sent). Return the number of deleted rows."""
    deleted = 0
    for nonce in nonces:
        deleted += int(conn.execute("DELETE FROM auth_sessions WHERE nonce=?", (nonce,)).rowcount)
    conn.commit()
    return deleted


def delete_session(conn: sqlite3.Connection, token: str) -> int:
    """세션 행 하나를 지운다(로그아웃). 형식이 맞지 않는 값은 DB에 묻지 않는다."""
    if not dbm.plausible_session_token(token):
        return 0
    cur = conn.execute("DELETE FROM auth_sessions WHERE session_token=?", (dbm.hash_session_token(token),))
    conn.commit()
    return int(cur.rowcount)


def revoke_other_sessions(conn: sqlite3.Connection, account_id: int, *, keep_token: str | None) -> int:
    """그 계정의 승인된 세션(부트스트랩 링크 포함) 중 ``keep_token``을 뺀 나머지를 지운다. OAuth·API 토큰은 건드리지 않는다."""
    cur = conn.execute(
        "DELETE FROM auth_sessions WHERE account_id=? AND approved=1 AND session_token IS NOT ?",
        (account_id, None if keep_token is None else dbm.hash_session_token(keep_token)),
    )
    conn.commit()
    return int(cur.rowcount)


def preview_release_username(
    conn: sqlite3.Connection,
    username: str,
    *,
    auth_conn: sqlite3.Connection | None = None,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """초기화 대상 잔여 항목 미리보기 데이터 반환."""
    return AccountStore(conn).preview_release_username(username, auth_conn=auth_conn, data_dir=data_dir)


def release_username(
    conn: sqlite3.Connection,
    username: str,
    released_by: int,
    *,
    auth_conn: sqlite3.Connection | None = None,
    now: float | None = None,
) -> bool:
    """username_tombstones의 released_at, released_by 업데이트 및 410 표식 해제."""
    return AccountStore(conn).release_username(username, released_by, auth_conn=auth_conn, now=now)
