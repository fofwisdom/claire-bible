"""``data/auth/auth.db``: 자격 비밀과 제어 평면 (설계 §13.3).

지식 DB(``claire.db``)와 분리한다. graph bundle·support bundle·내보내기에 비밀이 섞이지 않게 하고, 지식 DB 장애가 로그인으로 번지지 않게 하기 위해서다. 자체 ``meta.schema_version``을 1부터 둔다(v2: ``account_usage`` 일 적재 열, P4).

P1 범위: 스키마 전체 생성, 로컬 비밀번호(scrypt, §8.5), 로그인 실패 제한, 관리자 감사 기록. 초대·IdP·키 테이블은 만들기만 하고 다루지 않는다(P3–P5).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, TypedDict

from ..core import ids
from ..accounts.invites import (
    InvitationInfo,
    InviteError,
    InviteInactiveError,
    InviteNotFoundError,
    InviteValidationError,
    generate_invite_code,
    mask_invite_code,
    normalize_invite_code,
    validate_invite_code_syntax,
    validate_invite_params,
)
from .secrets import SecretDecryptionError, SecretError, SecretService, get_secret_service

# v3 (P5 L5-b): ``oidc_states``에 계정 연결용 ``account_id``를 더한다(§12-7, §13.3).
# v4 (유저 단위 기능): ``account_telegram_bots``(계정별 텔레그램 봇)와 ``account_backup_policies``(계정 백업 주기)를 더한다.
# v5 (Fedify sidecar FP1-2): adds ``actor_keys`` (federation actor key pairs, ``store/actor_keys.py``). The design document names this change "auth.db version 4" because it was written before v4 was used.
# v6 (key decryption audit, owner decision 2026-11-19): adds ``provider_key_decryptions`` (one row for each minute, account, key, process, and purpose; kept 31 days, ``store/provider_keys.py``).
# v7 (PWA notifications PN1, 2026-11-22): adds ``server_key_pairs`` (key pairs of the server that are not actor keys; the first is the VAPID pair of Web Push, ``store/notifications.py``).
# v8 (IdP completion XA1): adds ``account_identities.created_account`` and IdP session/secret/grant tables.
# v9 (Rauthy cutover email storage): adds ``account_emails`` table for canonical account email addresses.
# v10 (Rauthy JIT admin gate): adds ``rauthy_admin_gates`` table for temporary Rauthy admin console access.
# v11 (FNU3a FEP-ef61 portable identity): rebuilds ``actor_keys`` to permit ``portable_ed25519``.
# v12 (security review AUTH-4): ``idp_sessions.session_nonce`` and ``rauthy_admin_gates.session_nonce`` hold the digest of the session nonce, as ``auth_sessions.nonce`` in claire.db v89.
log = logging.getLogger("claire.store.auth_db")

AUTH_DB_SCHEMA_VERSION = 12
AUTH_DB_RELATIVE_PATH = Path("auth") / "auth.db"

# §8.5 scrypt 매개변수. n=2^15, r=8이면 128·n·r = 32MiB이므로 hashlib 기본 maxmem(32MiB)으로는
# 실패한다. ``SCRYPT_MAXMEM``을 함께 넘긴다.
SCRYPT_N = 1 << 15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SCRYPT_MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16

# 프로세스 안에서 동시에 도는 scrypt 계산 수의 상한. 계산 하나가 128·n·r = 32MiB를 쓰고, 라우트는
# ``asyncio.to_thread``(기본 스레드 풀, 최대 32개)로 부르므로 제한이 없으면 로그인 폭주가 1GiB 가까이 잡는다.
# 4면 최고 128MiB이고, 한 계산이 수십 ms라 정상 로그인은 거의 기다리지 않는다. 더미 계산도 같은 세마포어를 거친다
# (거치지 않으면 없는 계정의 응답 시간이 대기 시간만큼 달라진다).
SCRYPT_MAX_CONCURRENCY = 4
_SCRYPT_SLOTS = threading.BoundedSemaphore(SCRYPT_MAX_CONCURRENCY)

MIN_PASSWORD_LENGTH = 12

# Failure throttle (§8.5): exponential backoff on three keys, (username, IP group), (IP group), and (username). There is no fixed lock. An IP group is an IPv4 address or an IPv6 /64 network (`rate_limit_address_group`).
THROTTLE_WINDOW_SECONDS = 15 * 60
THROTTLE_FREE_FAILURES = 5          # 창 안에서 이만큼은 지연 없이 허용
# The delay cap of the (username, IP group) key: only one client guesses one name there.
THROTTLE_MAX_DELAY_SECONDS = 15 * 60
# The delay cap of the (IP group) key. Many clients can share one address (a reverse proxy without CLAIRE_TRUSTED_PROXIES, a NAT, a mobile network), so this key slows guessing across names but never blocks the sign-in of the others for long (security review RATE-1).
THROTTLE_IP_MAX_DELAY_SECONDS = 30
# The (username) key counts the failures of one name from all addresses. It has a higher free count than the other keys, so that it does not slow the owner of the name in normal use, and a short delay cap, so that an attacker cannot lock a known account out for long (security review AUTH-1a).
THROTTLE_USER_FREE_FAILURES = 20
THROTTLE_USER_MAX_DELAY_SECONDS = 30
# 무료 실패를 넘긴 첫 실패의 지연. 이후 실패마다 두 배(1, 2, 4, ... 초, 상한은 키의 상한).
_THROTTLE_BASE_DELAY_SECONDS = 1.0

PasswordRejectReason = Literal["invalid_characters", "too_short", "contains_username"]

# 비밀번호에 쓸 수 있는 문자(소유자 결정 2026-11-02): 영문 대소문자, 숫자, 표준 특수문자(ASCII 0x21–0x7E).
# 공백·비ASCII·제어문자는 거부한다. 새로 설정할 때만 적용하고, 저장된 해시 검증(verify_password)에는 적용하지 않는다.
PASSWORD_ALLOWED_MIN_CODEPOINT = 0x21
PASSWORD_ALLOWED_MAX_CODEPOINT = 0x7E


class PasswordRejected(ValueError):
    def __init__(self, reason: PasswordRejectReason) -> None:
        super().__init__(reason)
        self.reason: PasswordRejectReason = reason


@dataclass(frozen=True, slots=True)
class ThrottleDecision:
    allowed: bool
    # 허용되지 않을 때 다시 시도할 수 있는 시각(epoch 초). 허용이면 None.
    retry_after: float | None
    prior_retry_after: dict[str, float | None] = field(default_factory=dict)


def auth_db_path(data_dir: Path | str) -> Path:
    """``<data_dir>/auth/auth.db``."""
    return Path(data_dir) / AUTH_DB_RELATIVE_PATH


def connect_auth_db(path: Path | str) -> sqlite3.Connection:
    """auth.db를 열고(없으면 디렉터리·파일 생성) 스키마를 맞춘다. WAL, foreign_keys, busy_timeout은 `store.db.connect`와 같다.

    ``meta.schema_version``이 ``AUTH_DB_SCHEMA_VERSION``보다 크면 ``RuntimeError``(다운그레이드 거부).
    """
    p = Path(path)
    _ensure_private_dir(p.parent)
    _ensure_private_file(p)
    conn = sqlite3.connect(str(p), timeout=30.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=30000;")
        init_auth_db(conn)
        prune_stale_redemptions(conn)
        prune_stale_oidc_states(conn)
        prune_expired_idp_rows(conn)
        from .provider_keys import prune_key_decryptions

        prune_key_decryptions(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def init_auth_db(conn: sqlite3.Connection) -> None:
    """§13.3의 테이블을 멱등으로 만든다(A3)."""
    version = _stored_schema_version(conn)
    if version is not None and version > AUTH_DB_SCHEMA_VERSION:
        raise RuntimeError(
            "auth.db schema is newer than this code: "
            f"actual={version}, expected<={AUTH_DB_SCHEMA_VERSION}"
        )
    if version is not None and version < 1:
        raise RuntimeError(f"invalid auth.db schema_version: {version}")
    with conn:
        conn.executescript(_SCHEMA_SQL)
        # executescript는 열린 트랜잭션을 먼저 커밋한다. 아래 이관과 버전 기록은 한 트랜잭션으로 묶는다.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        _migrate_v2_account_usage_daily(conn)
        _migrate_v3_oidc_states_account_id(conn)
        _migrate_v6_provider_key_model_prefs(conn)
        _migrate_v8_identity_created_account(conn)
        _migrate_v9_account_emails(conn)
        _migrate_v10_rauthy_admin_gates(conn)
        _migrate_v11_portable_actor_keys(conn)
        _migrate_v12_session_nonce_digests(conn)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(AUTH_DB_SCHEMA_VERSION),),
        )
        conn.execute(
            "UPDATE meta SET value=? WHERE key='schema_version' AND CAST(value AS INTEGER) < ?",
            (str(AUTH_DB_SCHEMA_VERSION), AUTH_DB_SCHEMA_VERSION),
        )


# v2에서 ``account_usage``에 더한 열. ``CREATE TABLE IF NOT EXISTS``는 v1 테이블에 열을 더하지 못하므로 따로 넣는다.
_ACCOUNT_USAGE_V2_COLUMNS: tuple[tuple[str, str], ...] = (
    ("daily_day", "TEXT NOT NULL DEFAULT ''"),
    ("daily_ingests", "INTEGER NOT NULL DEFAULT 0"),
)


def _migrate_v2_account_usage_daily(conn: sqlite3.Connection) -> None:
    """v1 ``account_usage``에 v2 열을 더한다. 열이 이미 있으면 아무것도 하지 않는다(멱등, A3)."""
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(account_usage)")}
    for name, decl in _ACCOUNT_USAGE_V2_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE account_usage ADD COLUMN {name} {decl}")


def _migrate_v6_provider_key_model_prefs(conn: sqlite3.Connection) -> None:
    """Add model_prefs_json column to account_provider_keys if absent."""
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(account_provider_keys)")}
    if existing and "model_prefs_json" not in existing:
        conn.execute("ALTER TABLE account_provider_keys ADD COLUMN model_prefs_json TEXT NOT NULL DEFAULT '{}'")


_OIDC_STATES_V3_COLUMNS: tuple[tuple[str, str], ...] = (
    ("account_id", "INTEGER"),
)


def _migrate_v3_oidc_states_account_id(conn: sqlite3.Connection) -> None:
    """v2 ``oidc_states``에 v3 계정 연결용 ``account_id`` 열을 더한다(멱등, A3)."""
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(oidc_states)")}
    for name, decl in _OIDC_STATES_V3_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE oidc_states ADD COLUMN {name} {decl}")


def _migrate_v8_identity_created_account(conn: sqlite3.Connection) -> None:
    """Add `account_identities.created_account` (version 8, completion design XA1). The step is idempotent.

    Only the upgrade that adds the column sets the flag for old data: the earliest link of each account that has a `completed` redemption with method `oidc` or `oidc:<entry id>` is the link that the IdP signup made.
    """
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(account_identities)")}
    if "created_account" in existing:
        return
    conn.execute("ALTER TABLE account_identities ADD COLUMN created_account INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        """
        UPDATE account_identities SET created_account = 1
        WHERE account_id IN (SELECT account_id FROM invitation_redemptions WHERE status = 'completed' AND account_id IS NOT NULL AND (method = 'oidc' OR method LIKE 'oidc:%'))
          AND rowid = (SELECT o.rowid FROM account_identities o WHERE o.account_id = account_identities.account_id ORDER BY o.linked_at ASC, o.rowid ASC LIMIT 1)
        """
    )


def _migrate_v9_account_emails(conn: sqlite3.Connection) -> None:
    """Add `account_emails` table (version 9). The step is idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS account_emails (
            account_id INTEGER PRIMARY KEY,
            email TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'self_update',
            rauthy_synced INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL
        )
        """
    )


def _migrate_v10_rauthy_admin_gates(conn: sqlite3.Connection) -> None:
    """Add `rauthy_admin_gates` table and indexes (version 10). The step is idempotent."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rauthy_admin_gates (
            id TEXT PRIMARY KEY,
            account_id INTEGER NOT NULL,
            session_nonce TEXT NOT NULL,
            rauthy_sub TEXT NOT NULL,
            handoff_hash TEXT,
            handoff_expires_at REAL,
            gate_hash TEXT,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            revoked_at REAL,
            role_revoked_at REAL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_account ON rauthy_admin_gates(account_id, revoked_at, expires_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_handoff ON rauthy_admin_gates(handoff_hash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_gate ON rauthy_admin_gates(gate_hash)")


def _migrate_v11_portable_actor_keys(conn: sqlite3.Connection) -> None:
    """Rebuild ``actor_keys`` with ``portable_ed25519`` in the ``alg`` check constraint (version 11). The step is idempotent."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='actor_keys'").fetchone()
    if row is None or "'portable_ed25519'" in str(row[0]):
        return
    conn.execute("DROP TABLE IF EXISTS actor_keys_v11_new")
    conn.execute(
        """
        CREATE TABLE actor_keys_v11_new (
            account_id INTEGER NOT NULL,
            alg TEXT NOT NULL CHECK (alg IN ('rsa2048', 'ed25519', 'portable_ed25519')),
            public_jwk TEXT NOT NULL,
            private_ciphertext BLOB NOT NULL,
            private_nonce BLOB NOT NULL,
            key_version INTEGER NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (account_id, alg)
        )
        """
    )
    cols = "account_id, alg, public_jwk, private_ciphertext, private_nonce, key_version, created_at"
    conn.execute(f"INSERT INTO actor_keys_v11_new ({cols}) SELECT {cols} FROM actor_keys")
    conn.execute("DROP TABLE actor_keys")
    conn.execute("ALTER TABLE actor_keys_v11_new RENAME TO actor_keys")


# The stored form of a session nonce: ``store.db.hash_session_token`` (claire.db v89). auth.db does not import ``store.db``, so the format is written here again; ``tests/test_session_token_digest.py`` checks that the two agree.
_SESSION_NONCE_DIGEST_PREFIX = "sha256:"


def session_nonce_digest(nonce: str) -> str:
    """The digest form of a session nonce, as ``store.db.hash_session_token`` makes it."""
    return _SESSION_NONCE_DIGEST_PREFIX + hashlib.sha256(nonce.encode("utf-8")).hexdigest()


def _migrate_v12_session_nonce_digests(conn: sqlite3.Connection) -> None:
    """Replace each ``session_nonce`` of ``idp_sessions`` and ``rauthy_admin_gates`` that is not a digest with its digest (version 12). Before claire.db v89 the nonce of a browser session was its token, so these rows held live tokens. claire.db v89 changes ``auth_sessions.nonce`` with the same function, so the link of each IdP session to its browser session stays. The step is idempotent and needs no operator action."""
    conn.execute("SAVEPOINT auth_v12_session_nonce_digests")
    try:
        for table in ("idp_sessions", "rauthy_admin_gates"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
                continue
            rows = conn.execute(f"SELECT session_nonce FROM {table} WHERE session_nonce NOT LIKE 'sha256:%'").fetchall()
            for (nonce,) in rows:
                conn.execute(f"UPDATE {table} SET session_nonce=? WHERE session_nonce=?", (session_nonce_digest(str(nonce)), nonce))
    except sqlite3.Error:
        conn.execute("ROLLBACK TO SAVEPOINT auth_v12_session_nonce_digests")
        conn.execute("RELEASE SAVEPOINT auth_v12_session_nonce_digests")
        raise
    conn.execute("RELEASE SAVEPOINT auth_v12_session_nonce_digests")


# --- 로컬 비밀번호 ----------------------------------------------------------------


def check_password_policy(password: str, *, username: str | None) -> None:
    """검사 순서: 허용 밖 문자(ASCII 0x21–0x7E 밖: 공백·비ASCII·제어문자)가 있으면 ``invalid_characters``, 12자 미만이면 ``too_short``, USERNAME을 대소문자 무시로 포함하면 ``contains_username``."""
    if any(
        not (PASSWORD_ALLOWED_MIN_CODEPOINT <= ord(ch) <= PASSWORD_ALLOWED_MAX_CODEPOINT)
        for ch in password
    ):
        raise PasswordRejected("invalid_characters")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordRejected("too_short")
    if username and username.casefold() in password.casefold():
        raise PasswordRejected("contains_username")


def set_password(
    conn: sqlite3.Connection,
    account_id: int,
    password: str,
    *,
    username: str | None,
    now: float | None = None,
) -> None:
    """정책을 검사하고 새 솔트로 해시해 ``account_passwords``에 넣거나 바꾼다. ``params``에 n·r·p·dklen을 JSON으로 저장한다."""
    check_password_policy(password, username=username)
    params = _current_params()
    salt = os.urandom(SALT_BYTES)
    digest = _scrypt(password, salt, params)
    ts = time.time() if now is None else now
    with conn:
        conn.execute(
            """
            INSERT INTO account_passwords(account_id, algo, params, salt, hash, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                algo=excluded.algo, params=excluded.params, salt=excluded.salt,
                hash=excluded.hash, updated_at=excluded.updated_at
            """,
            (account_id, _ALGO, json.dumps(params, sort_keys=True), salt, digest, ts),
        )


def has_password(conn: sqlite3.Connection, account_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM account_passwords WHERE account_id=?", (account_id,)
    ).fetchone()
    return row is not None


def verify_password(conn: sqlite3.Connection, account_id: int | None, password: str) -> bool:
    """저장된 매개변수로 다시 계산해 ``hmac.compare_digest``로 비교한다.

    ``account_id``가 None이거나 행이 없어도 같은 비용의 더미 계산을 한 뒤 False를 낸다. 계정 존재 여부가 응답 시간으로 드러나지 않게 하기 위해서다(§8.5).
    """
    row = None
    if account_id is not None:
        row = conn.execute(
            "SELECT algo, params, salt, hash FROM account_passwords WHERE account_id=?",
            (account_id,),
        ).fetchone()
    if row is None:
        # 계정 유무가 응답 시간으로 드러나지 않게 같은 비용으로 계산하고 버린다.
        hmac.compare_digest(_scrypt(password, _DUMMY_SALT, _DUMMY_PARAMS), _DUMMY_HASH)
        return False
    algo, params_json, salt, stored = row[0], row[1], row[2], row[3]
    if algo != _ALGO:
        raise RuntimeError(f"unsupported password algo in auth.db: {algo!r}")
    params = _parse_params(params_json)
    return hmac.compare_digest(_scrypt(password, bytes(salt), params), bytes(stored))


# --- 로그인 실패 제한 -------------------------------------------------------------


def begin_login_attempt(
    conn: sqlite3.Connection, *, username: str, ip: str, now: float | None = None
) -> ThrottleDecision:
    """비밀번호를 검증하기 **전에** 부른다. 한 트랜잭션(``BEGIN IMMEDIATE``) 안에서 판정과 기록을 함께 한다.

    - 세 키 중 하나라도 ``retry_after``가 미래면 아무것도 기록하지 않고 거부를 반환한다(거부한 시도는 세지 않는다).
    - 허용이면 이 시도를 실패로 미리 센다. 검증이 실패하면 더 할 일이 없고, 성공하면 `settle_login_success`를 부른다.

    확인과 기록 사이에 틈이 있으면(확인 → scrypt 수십 ms → 실패 기록) 동시 요청이 모두 확인을 통과해 무료 실패 수를 넘겨 검증에 닿는다. 그래서 둘을 한 쓰기 트랜잭션으로 묶는다.
    """
    ts = time.time() if now is None else now
    if conn.in_transaction:
        raise RuntimeError("begin_login_attempt needs its own transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        decision = check_login_throttle(conn, username=username, ip=ip, now=ts)
        if decision.allowed:
            _user_ip_key, *shared_rules = _throttle_key_rules(username, ip)
            prior_retry_after: dict[str, float | None] = {}
            for key, _free, _cap in shared_rules:
                row = conn.execute("SELECT retry_after FROM login_throttle WHERE key=?", (key,)).fetchone()
                prior_retry_after[key] = float(row[0]) if row is not None and row[0] is not None else None
            _increment_failures(conn, username=username, ip=ip, ts=ts)
            decision = replace(decision, prior_retry_after=prior_retry_after)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return decision


def settle_login_success(conn: sqlite3.Connection, *, username: str, ip: str, prior_retry_after: dict[str, float | None] | None = None) -> None:
    """`begin_login_attempt`로 미리 센 시도가 성공했을 때 부른다.

    ``(username, IP)`` 키는 지운다. ``(IP)`` 키와 ``(username)`` 키에서는 미리 센 이 시도 하나만 되돌린다. 성공은 실패가 아니므로 같은 IP의 정상 로그인이 백오프를 쌓지 않게 하고, 그 IP나 그 이름의 다른 실패는 그대로 남긴다. 되돌린 뒤 실패 수가 무료 범위면 ``retry_after``를 지우고, 아니면 직전 ``retry_after``(없으면 기존 값)를 유지한다.
    """
    (user_ip_key, _free, _cap), *shared_rules = _throttle_key_rules(username, ip)
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM login_throttle WHERE key=?", (user_ip_key,))
        for key, free, cap in shared_rules:
            row = conn.execute(
                "SELECT failures FROM login_throttle WHERE key=?", (key,)
            ).fetchone()
            if row is None:
                continue
            failures = max(0, int(row[0]) - 1)
            if _throttle_delay(failures, free=free, cap=cap) > 0:
                if prior_retry_after is not None and key in prior_retry_after:
                    conn.execute("UPDATE login_throttle SET failures=?, retry_after=? WHERE key=?", (failures, prior_retry_after[key], key))
                else:
                    conn.execute("UPDATE login_throttle SET failures=? WHERE key=?", (failures, key))
            else:
                conn.execute(
                    "UPDATE login_throttle SET failures=?, retry_after=NULL WHERE key=?",
                    (failures, key),
                )


def check_login_throttle(
    conn: sqlite3.Connection, *, username: str, ip: str, now: float | None = None
) -> ThrottleDecision:
    """세 키 중 하나라도 ``retry_after``가 미래면 거부한다. 계정이 없는 이름도 똑같이 센다. 읽기만 한다.

    라우트는 이 함수와 `record_login_failure`를 따로 부르지 않고 `begin_login_attempt`를 쓴다(둘 사이 틈이 TOCTOU다).
    ``login_throttle.key``에는 USERNAME 원문을 넣지 않는다(해시한 값을 쓴다).
    """
    ts = time.time() if now is None else now
    retry: float | None = None
    for key in _throttle_keys(username, ip):
        row = conn.execute(
            "SELECT retry_after FROM login_throttle WHERE key=?", (key,)
        ).fetchone()
        if row is not None and row[0] is not None and row[0] > ts:
            retry = row[0] if retry is None else max(retry, row[0])
    return ThrottleDecision(allowed=retry is None, retry_after=retry)


def record_login_failure(
    conn: sqlite3.Connection, *, username: str, ip: str, now: float | None = None
) -> ThrottleDecision:
    """세 키의 실패 수를 올리고 갱신된 결정을 반환한다. 창이 지난 키는 새로 센다."""
    ts = time.time() if now is None else now
    with conn:
        if not conn.in_transaction:
            # 두 프로세스가 같은 키를 동시에 올릴 때 읽기-쓰기 사이에 끼어들지 못하게 한다.
            conn.execute("BEGIN IMMEDIATE")
        return _increment_failures(conn, username=username, ip=ip, ts=ts)


def _increment_failures(
    conn: sqlite3.Connection, *, username: str, ip: str, ts: float
) -> ThrottleDecision:
    """열린 쓰기 트랜잭션 안에서 세 키의 실패 수를 하나씩 올린다. 각 키는 자기 무료 실패 수와 지연 상한을 쓴다."""
    retry: float | None = None
    for key, free, cap in _throttle_key_rules(username, ip):
        row = conn.execute(
            "SELECT failures, window_start, retry_after FROM login_throttle WHERE key=?",
            (key,),
        ).fetchone()
        if row is None or _window_expired(row[1], row[2], ts):
            failures, window_start = 1, ts
        else:
            failures, window_start = int(row[0]) + 1, float(row[1])
        delay = _throttle_delay(failures, free=free, cap=cap)
        key_retry = ts + delay if delay > 0 else None
        conn.execute(
            """
            INSERT INTO login_throttle(key, failures, window_start, retry_after)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                failures=excluded.failures, window_start=excluded.window_start,
                retry_after=excluded.retry_after
            """,
            (key, failures, window_start, key_retry),
        )
        if key_retry is not None:
            retry = key_retry if retry is None else max(retry, key_retry)
    return ThrottleDecision(allowed=retry is None, retry_after=retry)


def prune_login_throttle(conn: sqlite3.Connection, *, now: float | None = None) -> int:
    """창과 ``retry_after``가 모두 지난 행을 지우고 지운 행 수를 반환한다.

    판정은 ``_window_expired``와 같다. 그런 행은 다음 실패 때 어차피 새로 세므로 지워도 백오프가 줄지 않는다. ``retry_after``만 지난 행을 지우면 공격자가 창마다 무료 실패를 다시 얻는다.
    """
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute(
            """
            DELETE FROM login_throttle
            WHERE ? - window_start >= ?
              AND (retry_after IS NULL OR ? - retry_after >= ?)
            """,
            (ts, THROTTLE_WINDOW_SECONDS, ts, THROTTLE_WINDOW_SECONDS),
        )
    return int(cur.rowcount)


def record_login_success(conn: sqlite3.Connection, *, username: str, ip: str) -> None:
    """(username, IP) 키만 지운다. (IP) 키와 (username) 키는 남긴다(한 IP의 여러 이름 대입과 여러 IP의 한 이름 대입을 계속 센다)."""
    user_ip_key = _throttle_keys(username, ip)[0]
    with conn:
        conn.execute("DELETE FROM login_throttle WHERE key=?", (user_ip_key,))


# --- 관리자 감사 기록 -------------------------------------------------------------


def record_admin_audit(
    conn: sqlite3.Connection,
    *,
    actor_account_id: int,
    action: str,
    target_account_id: int | None = None,
    detail: dict[str, Any] | None = None,
    now: float | None = None,
) -> int:
    """행을 추가하고 id를 반환한다. ``detail``에 ``username`` 키가 있으면 ``ValueError``(K4: 감사 기록은 account_id로만)."""
    detail_json: str | None = None
    if detail is not None:
        _reject_username_keys(detail)
        detail_json = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute(
            """
            INSERT INTO admin_audit(at, actor_account_id, action, target_account_id, detail_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts, actor_account_id, action, target_account_id, detail_json),
        )
    return int(cur.lastrowid)


def list_admin_audit(conn: sqlite3.Connection, *, limit: int = 100) -> list[dict[str, Any]]:
    """최근 것부터."""
    if limit < 1:
        raise ValueError(f"limit must be >= 1: {limit}")
    rows = conn.execute(
        """
        SELECT id, at, actor_account_id, action, target_account_id, detail_json
        FROM admin_audit ORDER BY at DESC, id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "id": r[0],
            "at": r[1],
            "actor_account_id": r[2],
            "action": r[3],
            "target_account_id": r[4],
            "detail": json.loads(r[5]) if r[5] is not None else None,
        }
        for r in rows
    ]


# --- 내부 ----------------------------------------------------------------------

_ALGO = "scrypt"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS account_passwords (
    account_id INTEGER PRIMARY KEY,
    algo TEXT NOT NULL, params TEXT NOT NULL,
    salt BLOB NOT NULL, hash BLOB NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS account_identities (
    iss TEXT NOT NULL, sub TEXT NOT NULL,
    account_id INTEGER NOT NULL, provider_id TEXT NOT NULL,
    linked_at REAL NOT NULL, last_login_at REAL,
    created_account INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (iss, sub)
);
CREATE TABLE IF NOT EXISTS idp_client_secrets (
    provider_id TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS idp_sessions (
    session_nonce TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL, provider_id TEXT NOT NULL,
    iss TEXT NOT NULL, sub TEXT NOT NULL, sid TEXT,
    id_token TEXT NOT NULL,
    created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_idp_sessions_sid ON idp_sessions(provider_id, sid);
CREATE INDEX IF NOT EXISTS idx_idp_sessions_account ON idp_sessions(account_id);
CREATE TABLE IF NOT EXISTS idp_account_grants (
    account_id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL, iss TEXT NOT NULL, sub TEXT NOT NULL,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    updated_at REAL NOT NULL,
    last_check_at REAL, last_check_result TEXT,
    suspended_by_idp_at REAL
);
CREATE TABLE IF NOT EXISTS idp_pending_signups (
    key TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS idp_logout_jti (
    iss TEXT NOT NULL, jti TEXT NOT NULL, expires_at REAL NOT NULL,
    PRIMARY KEY (iss, jti)
);
CREATE TABLE IF NOT EXISTS account_provider_keys (
    id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, provider TEXT NOT NULL,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, status TEXT NOT NULL,
    created_at REAL NOT NULL, last_verified_at REAL, last_used_at REAL,
    model_prefs_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (account_id, provider)
);
CREATE TABLE IF NOT EXISTS invitations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id INTEGER UNIQUE NOT NULL,
    code_hmac TEXT UNIQUE NOT NULL,
    code_ciphertext BLOB NOT NULL, code_nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    created_by INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    max_uses INTEGER NOT NULL CHECK (max_uses BETWEEN 1 AND 5),
    uses_count INTEGER NOT NULL DEFAULT 0,
    reserved_username TEXT,
    note TEXT NOT NULL DEFAULT '',
    revoked_at REAL, revoked_by INTEGER,
    CHECK (uses_count <= max_uses),
    CHECK (reserved_username IS NULL OR max_uses = 1)
);
CREATE TABLE IF NOT EXISTS invitation_redemptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invitation_id INTEGER NOT NULL REFERENCES invitations(id),
    account_id INTEGER,
    method TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at REAL NOT NULL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_redemptions_invitation
    ON invitation_redemptions(invitation_id, status);
CREATE INDEX IF NOT EXISTS idx_redemptions_account
    ON invitation_redemptions(account_id, status);
CREATE TABLE IF NOT EXISTS oidc_states (
    key TEXT PRIMARY KEY, provider_id TEXT NOT NULL,
    state TEXT NOT NULL, nonce TEXT NOT NULL, code_verifier TEXT NOT NULL,
    purpose TEXT NOT NULL,
    invitation_id INTEGER,
    account_id INTEGER,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oidc_states_expires ON oidc_states(expires_at);
CREATE TABLE IF NOT EXISTS login_throttle (
    key TEXT PRIMARY KEY, failures INTEGER NOT NULL,
    window_start REAL NOT NULL, retry_after REAL
);
CREATE TABLE IF NOT EXISTS account_usage (
    account_id INTEGER NOT NULL, period TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
    ingests INTEGER NOT NULL DEFAULT 0,
    daily_day TEXT NOT NULL DEFAULT '',
    daily_ingests INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, period)
);
CREATE TABLE IF NOT EXISTS account_telegram_bots (
    account_id INTEGER PRIMARY KEY,
    key_id TEXT NOT NULL,
    ciphertext BLOB NOT NULL, nonce BLOB NOT NULL, key_version INTEGER NOT NULL,
    fingerprint TEXT NOT NULL,
    bot_id INTEGER NOT NULL UNIQUE,
    bot_username TEXT NOT NULL DEFAULT '',
    allowed_user_ids TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'pending',
    last_error TEXT,
    status_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS account_backup_policies (
    account_id INTEGER PRIMARY KEY,
    schedule TEXT NOT NULL DEFAULT 'off' CHECK (schedule IN ('off', 'daily', 'weekly')),
    keep INTEGER NOT NULL DEFAULT 3 CHECK (keep BETWEEN 1 AND 10),
    last_run_at REAL,
    last_status TEXT,
    last_error TEXT,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS actor_keys (
    account_id INTEGER NOT NULL,
    alg TEXT NOT NULL CHECK (alg IN ('rsa2048', 'ed25519', 'portable_ed25519')),
    public_jwk TEXT NOT NULL,
    private_ciphertext BLOB NOT NULL,
    private_nonce BLOB NOT NULL,
    key_version INTEGER NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (account_id, alg)
);
CREATE TABLE IF NOT EXISTS server_key_pairs (
    name TEXT PRIMARY KEY,
    public_key TEXT NOT NULL,
    private_ciphertext BLOB NOT NULL,
    private_nonce BLOB NOT NULL,
    key_version INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_key_decryptions (
    account_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    process TEXT NOT NULL,
    purpose TEXT NOT NULL,
    minute INTEGER NOT NULL,
    count INTEGER NOT NULL,
    first_at REAL NOT NULL,
    last_at REAL NOT NULL,
    PRIMARY KEY (account_id, provider, fingerprint, process, purpose, minute)
);
CREATE INDEX IF NOT EXISTS idx_provider_key_decryptions_last_at ON provider_key_decryptions(last_at);
CREATE TABLE IF NOT EXISTS account_emails (
    account_id INTEGER PRIMARY KEY,
    email TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'self_update',
    rauthy_synced INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rauthy_admin_gates (
    id TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL,
    session_nonce TEXT NOT NULL,
    rauthy_sub TEXT NOT NULL,
    handoff_hash TEXT,
    handoff_expires_at REAL,
    gate_hash TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL,
    role_revoked_at REAL
);
CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_account ON rauthy_admin_gates(account_id, revoked_at, expires_at);
CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_handoff ON rauthy_admin_gates(handoff_hash);
CREATE INDEX IF NOT EXISTS idx_rauthy_admin_gates_gate ON rauthy_admin_gates(gate_hash);
CREATE TABLE IF NOT EXISTS admin_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
    actor_account_id INTEGER NOT NULL, action TEXT NOT NULL,
    target_account_id INTEGER, detail_json TEXT
);
"""


def _ensure_private_dir(d: Path) -> None:
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(d, 0o700)


def _ensure_private_file(p: Path) -> None:
    # sqlite3.connect가 umask대로 파일을 만들기 전에 0600으로 먼저 만든다. WAL·SHM 파일은 SQLite가 본 파일 권한을 따른다.
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    if os.name == "posix":
        os.chmod(p, 0o600)


def _stored_schema_version(conn: sqlite3.Connection) -> int | None:
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
    ).fetchone()
    if has_meta is None:
        return None
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"invalid auth.db schema_version: {row[0]!r}") from exc


def _current_params() -> dict[str, int]:
    return {"n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "dklen": SCRYPT_DKLEN}


def _parse_params(raw: str) -> dict[str, int]:
    try:
        params = json.loads(raw)
        parsed = {k: params[k] for k in ("n", "r", "p", "dklen")}
    except (ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"invalid scrypt params in auth.db: {raw!r}") from exc
    if not all(type(v) is int and v > 0 for v in parsed.values()):
        raise RuntimeError(f"invalid scrypt params in auth.db: {raw!r}")
    return parsed


def _scrypt(password: str, salt: bytes, params: dict[str, int]) -> bytes:
    with _SCRYPT_SLOTS:
        return hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=params["n"],
            r=params["r"],
            p=params["p"],
            dklen=params["dklen"],
            maxmem=SCRYPT_MAXMEM,
        )


# 없는 계정 검증용. 맞힐 수 없는 무작위 비밀번호로 모듈 로드 시 한 번 만든다.
_DUMMY_PARAMS = _current_params()
_DUMMY_SALT = os.urandom(SALT_BYTES)
_DUMMY_HASH = _scrypt(secrets.token_urlsafe(32), _DUMMY_SALT, _DUMMY_PARAMS)


def rate_limit_address_group(ip: str) -> str:
    """The address group that an IP-keyed limit counts: an IPv4 address as it is, an IPv6 address as its /64 network (``2001:db8:1:2::/64``), and an IPv4-mapped IPv6 address as its IPv4 address.

    One IPv6 subscriber usually gets a whole /64, so a limit for each IPv6 address does not limit one client. A value that is not an IP address (``-`` when the request has no peer) is the group of itself.
    """
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(address) >> 64 << 64, 64)))
    return str(address)


def _throttle_key_rules(username: str, ip: str) -> tuple[tuple[str, int, float], ...]:
    """``(key, free failures, delay cap)`` of the three keys, in the order ``(username, IP group)``, ``(IP group)``, ``(username)``. USERNAME 원문이 남지 않게 SHA-256으로 줄인다."""
    group = rate_limit_address_group(ip)
    pair = json.dumps([username.lower(), group], ensure_ascii=False).encode("utf-8")
    user_ip = "user_ip:" + hashlib.sha256(b"claire-login-throttle-v1\0" + pair).hexdigest()
    ip_only = "ip:" + hashlib.sha256(
        b"claire-login-throttle-v1\0" + group.encode("utf-8")
    ).hexdigest()
    user_only = "user:" + hashlib.sha256(
        b"claire-login-throttle-user-v1\0" + username.lower().encode("utf-8")
    ).hexdigest()
    return (
        (user_ip, THROTTLE_FREE_FAILURES, float(THROTTLE_MAX_DELAY_SECONDS)),
        (ip_only, THROTTLE_FREE_FAILURES, float(THROTTLE_IP_MAX_DELAY_SECONDS)),
        (user_only, THROTTLE_USER_FREE_FAILURES, float(THROTTLE_USER_MAX_DELAY_SECONDS)),
    )


def _throttle_keys(username: str, ip: str) -> tuple[str, str, str]:
    """``(username, IP group)``·``(IP group)``·``(username)`` 키."""
    user_ip, ip_only, user_only = (key for key, _free, _cap in _throttle_key_rules(username, ip))
    return user_ip, ip_only, user_only


def _window_expired(window_start: float, retry_after: float | None, now: float) -> bool:
    """창이 지났는지. 지연이 붙은 키는 대기가 끝난 뒤로도 창 길이만큼 조용해야 새로 센다.

    ``window_start``만 보면 누적 대기(1+2+...+512초)가 창(15분)보다 길어 상한에 닿기 전에 매번 초기화되고, 공격자가 창마다 무료 실패를 다시 얻는다.
    """
    if now - window_start < THROTTLE_WINDOW_SECONDS:
        return False
    return retry_after is None or now - retry_after >= THROTTLE_WINDOW_SECONDS


def _throttle_delay(failures: int, *, free: int, cap: float) -> float:
    over = failures - free
    if over <= 0:
        return 0.0
    exponent = min(over - 1, 62)
    return float(min(cap, _THROTTLE_BASE_DELAY_SECONDS * (2**exponent)))


def _reject_username_keys(value: Any) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and k.lower() == "username":
                raise ValueError("admin audit detail must not contain 'username' (K4)")
            _reject_username_keys(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _reject_username_keys(v)


# --- 초대 (설계 §8.8, §13.3, §15 S12) ----------------------------------------------

INVITATION_HMAC_PURPOSE = "invitation_code"
INVITATION_RATE_LIMIT_WINDOW_SECONDS = 60.0
INVITATION_RATE_LIMIT_MAX_FAILURES = 10


def _invite_throttle_key(ip: str) -> str:
    """The key of the IP group (`rate_limit_address_group`). The block of this key ends at the end of its window (at most ``INVITATION_RATE_LIMIT_WINDOW_SECONDS``), so a shared address cannot block the invitations of the others for long."""
    group = rate_limit_address_group(ip)
    return "invite_fail_ip:" + hashlib.sha256(b"claire-invite-throttle-v1\0" + group.encode("utf-8")).hexdigest()


def check_invite_throttle(conn: sqlite3.Connection, *, ip: str, now: float | None = None) -> ThrottleDecision:
    """존재하지 않는 코드 조회 실패가 분당 10회를 넘으면 차단/지연 결정을 반환한다."""
    ts = time.time() if now is None else now
    key = _invite_throttle_key(ip)
    row = conn.execute("SELECT retry_after FROM login_throttle WHERE key=?", (key,)).fetchone()
    if row is not None and row[0] is not None and row[0] > ts:
        return ThrottleDecision(allowed=False, retry_after=float(row[0]))
    return ThrottleDecision(allowed=True, retry_after=None)


def record_invite_failure(conn: sqlite3.Connection, *, ip: str, now: float | None = None) -> ThrottleDecision:
    """틀린(존재하지 않거나 문법 오류인) 코드 조회 시 실패를 기록한다."""
    ts = time.time() if now is None else now
    key = _invite_throttle_key(ip)
    nested = conn.in_transaction
    if not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT failures, window_start, retry_after FROM login_throttle WHERE key=?", (key,)).fetchone()
        if row is None or (ts - float(row[1])) >= INVITATION_RATE_LIMIT_WINDOW_SECONDS:
            failures, window_start = 1, ts
        else:
            failures, window_start = int(row[0]) + 1, float(row[1])
        retry_after = (window_start + INVITATION_RATE_LIMIT_WINDOW_SECONDS) if failures > INVITATION_RATE_LIMIT_MAX_FAILURES else None
        conn.execute(
            """
            INSERT INTO login_throttle (key, failures, window_start, retry_after)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                failures=excluded.failures, window_start=excluded.window_start,
                retry_after=excluded.retry_after
            """,
            (key, failures, window_start, retry_after),
        )
        if not nested and conn.in_transaction:
            conn.commit()
    except BaseException:
        if not nested and conn.in_transaction:
            conn.rollback()
        raise
    return ThrottleDecision(allowed=retry_after is None, retry_after=retry_after)


def create_invitation(
    conn: sqlite3.Connection,
    *,
    created_by: int,
    max_uses: int = 1,
    expires_in: float | None = None,
    expires_at: float | None = None,
    reserved_username: str | None = None,
    note: str = "",
    code: str | None = None,
    id_salt: bytes | None = None,
    secret_service: SecretService | None = None,
    now: float | None = None,
) -> InvitationInfo:
    """초대를 생성하고 HMAC 색인 및 AES-256-GCM 암호화 사본을 저장한다."""
    ts = time.time() if now is None else now
    if expires_at is None:
        dur = float(expires_in) if expires_in is not None else float(7 * 86400)
        expires_at_val = ts + dur
    else:
        dur = float(expires_at) - ts
        expires_at_val = float(expires_at)

    norm_reserved = reserved_username.strip() if reserved_username and reserved_username.strip() else None
    validate_invite_params(max_uses, dur, norm_reserved)

    code_val = code if code is not None else generate_invite_code()
    norm_code = normalize_invite_code(code_val)
    if not validate_invite_code_syntax(norm_code):
        raise InviteValidationError(f"Invalid invite code syntax: {code_val!r}")

    sec = secret_service or get_secret_service()
    code_hmac = sec.hmac_index(norm_code, purpose=INVITATION_HMAC_PURPOSE)

    salt = id_salt if id_salt is not None else sec.derive_hmac_key("invitation_id_salt")
    unix_ms = int(ts * 1000)
    holder: dict[str, int] = {}

    def _insert(candidate_public_id: int) -> None:
        enc = sec.encrypt(norm_code, aad=f"invitation|{candidate_public_id}")
        cur = conn.execute(
            """
            INSERT INTO invitations (
                public_id, code_hmac, code_ciphertext, code_nonce, key_version,
                created_by, created_at, expires_at, max_uses, uses_count,
                reserved_username, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                candidate_public_id,
                code_hmac,
                enc.ciphertext,
                enc.nonce,
                enc.key_version,
                created_by,
                ts,
                expires_at_val,
                max_uses,
                norm_reserved,
                note.strip(),
            ),
        )
        holder["row_id"] = int(cur.lastrowid)

    with conn:
        public_id = ids.insert_with_timestamp_id(
            conn,
            table="invitations",
            column="public_id",
            salt=salt,
            insert=_insert,
            now_ms=lambda: unix_ms,
        )
    row_id = holder["row_id"]

    return InvitationInfo(
        id=row_id,
        public_id=public_id,
        code_masked=mask_invite_code(norm_code),
        created_by=created_by,
        created_at=ts,
        expires_at=expires_at_val,
        max_uses=max_uses,
        uses_count=0,
        reserved_username=norm_reserved,
        note=note.strip(),
        revoked_at=None,
        revoked_by=None,
        code=norm_code,
    )


def get_invitation_by_code(
    conn: sqlite3.Connection,
    code: str,
    *,
    check_active: bool = True,
    secret_service: SecretService | None = None,
    now: float | None = None,
) -> InvitationInfo:
    """정규화 코드의 HMAC 색인으로 조회 후 복호화하여 반환한다. 없으면 404, 비활성은 410 상태 예외를 낸다."""
    norm_code = normalize_invite_code(code)
    if not validate_invite_code_syntax(norm_code):
        raise InviteNotFoundError(f"Invalid invite code syntax: {code!r}")

    sec = secret_service or get_secret_service()
    code_hmac = sec.hmac_index(norm_code, purpose=INVITATION_HMAC_PURPOSE)

    row = conn.execute(
        """
        SELECT id, public_id, code_hmac, code_ciphertext, code_nonce, key_version,
               created_by, created_at, expires_at, max_uses, uses_count,
               reserved_username, note, revoked_at, revoked_by
        FROM invitations WHERE code_hmac=?
        """,
        (code_hmac,),
    ).fetchone()
    if row is None:
        raise InviteNotFoundError(f"Invitation with code {norm_code} not found")

    try:
        raw_code = sec.decrypt(
            row["code_ciphertext"],
            row["code_nonce"],
            aad=f"invitation|{row['public_id']}",
            key_version=row["key_version"],
        )
    except SecretDecryptionError:
        raw_code = sec.decrypt(
            row["code_ciphertext"],
            row["code_nonce"],
            aad=f"invitation|{row['id']}",
            key_version=row["key_version"],
        )
    decrypted_code = raw_code.decode("utf-8")

    info = InvitationInfo(
        id=row["id"],
        public_id=row["public_id"],
        code_masked=mask_invite_code(decrypted_code),
        created_by=row["created_by"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        max_uses=row["max_uses"],
        uses_count=row["uses_count"],
        reserved_username=row["reserved_username"],
        note=row["note"] or "",
        revoked_at=row["revoked_at"],
        revoked_by=row["revoked_by"],
        code=decrypted_code,
    )

    if check_active:
        ts = time.time() if now is None else now
        if info.revoked_at is not None:
            raise InviteInactiveError("revoked")
        if info.uses_count >= info.max_uses:
            raise InviteInactiveError("exhausted")
        if info.expires_at <= ts:
            raise InviteInactiveError("expired")

    return info


def get_invitation_by_id(
    conn: sqlite3.Connection,
    identifier: int,
    *,
    secret_service: SecretService | None = None,
) -> InvitationInfo | None:
    """id 또는 public_id로 초대를 조회해 복호화하여 반환한다."""
    sec = secret_service or get_secret_service()
    row = conn.execute(
        """
        SELECT id, public_id, code_hmac, code_ciphertext, code_nonce, key_version,
               created_by, created_at, expires_at, max_uses, uses_count,
               reserved_username, note, revoked_at, revoked_by
        FROM invitations WHERE id=? OR public_id=?
        """,
        (identifier, identifier),
    ).fetchone()
    if row is None:
        return None

    try:
        raw_code = sec.decrypt(
            row["code_ciphertext"],
            row["code_nonce"],
            aad=f"invitation|{row['public_id']}",
            key_version=row["key_version"],
        )
    except SecretDecryptionError:
        raw_code = sec.decrypt(
            row["code_ciphertext"],
            row["code_nonce"],
            aad=f"invitation|{row['id']}",
            key_version=row["key_version"],
        )
    decrypted_code = raw_code.decode("utf-8")

    return InvitationInfo(
        id=row["id"],
        public_id=row["public_id"],
        code_masked=mask_invite_code(decrypted_code),
        created_by=row["created_by"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        max_uses=row["max_uses"],
        uses_count=row["uses_count"],
        reserved_username=row["reserved_username"],
        note=row["note"] or "",
        revoked_at=row["revoked_at"],
        revoked_by=row["revoked_by"],
        code=decrypted_code,
    )


def revoke_invitation(
    conn: sqlite3.Connection,
    invitation_id: int,
    *,
    revoked_by: int,
    now: float | None = None,
) -> bool:
    """초대를 비활성화한다. 이미 비활성화되었거나 없으면 False."""
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute(
            """
            UPDATE invitations
            SET revoked_at=?, revoked_by=?
            WHERE (id=? OR public_id=?) AND revoked_at IS NULL
            """,
            (ts, revoked_by, invitation_id, invitation_id),
        )
    return cur.rowcount > 0


def redeem_invitation_atomic(
    conn: sqlite3.Connection,
    invitation_id: int,
    *,
    method: str = "local",
    account_callback: Callable[[], int],
    now: float | None = None,
) -> int:
    """초대를 조건부 원자적 UPDATE로 차감하고 콜백을 실행한다. 실패 시 uses_count를 복원하고 'failed'로 기록한다."""
    ts = time.time() if now is None else now
    if conn.in_transaction:
        raise RuntimeError("redeem_invitation_atomic needs its own transaction boundary")

    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            """
            UPDATE invitations
            SET uses_count = uses_count + 1
            WHERE (id=? OR public_id=?)
              AND revoked_at IS NULL
              AND expires_at > ?
              AND uses_count < max_uses
            """,
            (invitation_id, invitation_id, ts),
        )
        if cur.rowcount != 1:
            row = conn.execute(
                "SELECT id, revoked_at, expires_at, uses_count, max_uses FROM invitations WHERE id=? OR public_id=?",
                (invitation_id, invitation_id),
            ).fetchone()
            conn.rollback()
            if row is None:
                raise InviteNotFoundError(f"Invitation {invitation_id} not found")
            if row["revoked_at"] is not None:
                raise InviteInactiveError("revoked")
            if row["uses_count"] >= row["max_uses"]:
                raise InviteInactiveError("exhausted")
            if row["expires_at"] <= ts:
                raise InviteInactiveError("expired")
            raise InviteInactiveError("exhausted")

        cur_redemption = conn.execute(
            """
            INSERT INTO invitation_redemptions (invitation_id, method, status, started_at)
            VALUES ((SELECT id FROM invitations WHERE id=? OR public_id=?), ?, 'pending', ?)
            """,
            (invitation_id, invitation_id, method, ts),
        )
        redemption_id = int(cur_redemption.lastrowid)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise

    try:
        account_id = account_callback()
    except BaseException:
        with conn:
            conn.execute(
                "UPDATE invitations SET uses_count = max(0, uses_count - 1) WHERE id=? OR public_id=?",
                (invitation_id, invitation_id),
            )
            conn.execute(
                "UPDATE invitation_redemptions SET status='failed', finished_at=? WHERE id=?",
                (time.time() if now is None else now, redemption_id),
            )
        raise

    with conn:
        conn.execute(
            "UPDATE invitation_redemptions SET status='completed', account_id=?, finished_at=? WHERE id=?",
            (account_id, time.time() if now is None else now, redemption_id),
        )
    return account_id


def list_invitations(
    conn: sqlite3.Connection,
    query: Any = None,
    *,
    created_by: int | None = None,
    max_id: int | None = None,
    min_id: int | None = None,
    since_id: int | None = None,
    limit: int = 20,
    secret_service: SecretService | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """초대 컬렉션 커서 기반 목록과 전체 개수를 반환한다."""
    q_max_id = getattr(query, "max_id", max_id) if query is not None else max_id
    q_min_id = getattr(query, "min_id", min_id) if query is not None else min_id
    q_since_id = getattr(query, "since_id", since_id) if query is not None else since_id
    q_limit = getattr(query, "limit", limit) if query is not None else limit

    sec = secret_service or get_secret_service()
    if created_by is not None:
        total_row = conn.execute("SELECT COUNT(*) FROM invitations WHERE created_by = ?", (created_by,)).fetchone()
    else:
        total_row = conn.execute("SELECT COUNT(*) FROM invitations").fetchone()
    total_count = int(total_row[0]) if total_row is not None else 0

    if q_max_id is not None:
        if created_by is not None:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE created_by = ? AND public_id < ? ORDER BY public_id DESC LIMIT ?",
                (created_by, q_max_id, q_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE public_id < ? ORDER BY public_id DESC LIMIT ?",
                (q_max_id, q_limit),
            ).fetchall()
    elif q_min_id is not None:
        if created_by is not None:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE created_by = ? AND public_id > ? ORDER BY public_id ASC LIMIT ?",
                (created_by, q_min_id, q_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE public_id > ? ORDER BY public_id ASC LIMIT ?",
                (q_min_id, q_limit),
            ).fetchall()
        rows = list(reversed(rows))
    elif q_since_id is not None:
        if created_by is not None:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE created_by = ? AND public_id > ? ORDER BY public_id DESC LIMIT ?",
                (created_by, q_since_id, q_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE public_id > ? ORDER BY public_id DESC LIMIT ?",
                (q_since_id, q_limit),
            ).fetchall()
    else:
        if created_by is not None:
            rows = conn.execute(
                "SELECT * FROM invitations WHERE created_by = ? ORDER BY public_id DESC LIMIT ?",
                (created_by, q_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM invitations ORDER BY public_id DESC LIMIT ?",
                (q_limit,),
            ).fetchall()

    items: list[dict[str, Any]] = []
    now_ts = time.time()
    for row in rows:
        try:
            raw_code = sec.decrypt(
                row["code_ciphertext"],
                row["code_nonce"],
                aad=f"invitation|{row['public_id']}",
                key_version=row["key_version"],
            )
        except SecretDecryptionError:
            raw_code = sec.decrypt(
                row["code_ciphertext"],
                row["code_nonce"],
                aad=f"invitation|{row['id']}",
                key_version=row["key_version"],
            )
        code_str = raw_code.decode("utf-8")

        if row["revoked_at"] is not None:
            status = "revoked"
        elif row["uses_count"] >= row["max_uses"]:
            status = "exhausted"
        elif row["expires_at"] <= now_ts:
            status = "expired"
        else:
            status = "active"

        redemptions = conn.execute(
            "SELECT account_id FROM invitation_redemptions WHERE invitation_id=? AND status='completed'",
            (row["id"],),
        ).fetchall()
        account_ids = [int(r[0]) for r in redemptions if r[0] is not None]

        items.append({
            "id": row["id"],
            "public_id": ids.format_public_id(row["public_id"]),
            "code": code_str,
            "code_masked": mask_invite_code(code_str),
            "status": status,
            "uses_count": row["uses_count"],
            "max_uses": row["max_uses"],
            "created_by": row["created_by"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "revoked_at": row["revoked_at"],
            "revoked_by": row["revoked_by"],
            "reserved_username": row["reserved_username"],
            "note": row["note"] or "",
            "redeemed_account_ids": account_ids,
        })

    return items, total_count


def split_redemption_method(method: str) -> tuple[str, str | None]:
    """Split a stored redemption method into its kind and the IdP entry ID. `local` gives `("local", None)`, `oidc:keycloak` gives `("oidc", "keycloak")`, and the old form `oidc` gives `("oidc", None)`."""
    kind, sep, entry_id = method.partition(":")
    return kind, (entry_id or None) if sep else None


def list_completed_redemptions_by_invitations(
    conn: sqlite3.Connection,
    invitation_ids: list[int] | set[int] | tuple[int, ...],
) -> dict[int, list[dict[str, Any]]]:
    """Return completed invitation redemptions grouped by invitation_id in chronological order."""
    unique_ids = sorted({int(iid) for iid in invitation_ids})
    if not unique_ids:
        return {}
    placeholders = ",".join("?" for _ in unique_ids)
    rows = conn.execute(
        f"SELECT id, invitation_id, account_id, method, started_at, finished_at FROM invitation_redemptions WHERE invitation_id IN ({placeholders}) AND status = 'completed' AND account_id IS NOT NULL ORDER BY COALESCE(finished_at, started_at) ASC, id ASC",
        unique_ids,
    ).fetchall()
    grouped: dict[int, list[dict[str, Any]]] = {iid: [] for iid in unique_ids}
    for row in rows:
        iid = int(row["invitation_id"])
        method, idp_entry = split_redemption_method(str(row["method"]))
        grouped.setdefault(iid, []).append({
            "redemption_id": int(row["id"]),
            "invitation_id": iid,
            "account_id": int(row["account_id"]),
            "method": method,
            "idp_entry": idp_entry,
            "joined_at": float(row["finished_at"] if row["finished_at"] is not None else row["started_at"]),
        })
    return grouped


def list_all_completed_redemptions(
    conn: sqlite3.Connection,
    *,
    secret_service: SecretService | None = None,
) -> list[dict[str, Any]]:
    """Return all completed invitation redemptions joined with decrypted invitation metadata."""
    sec = secret_service or get_secret_service()
    rows = conn.execute(
        "SELECT r.id AS redemption_id, r.invitation_id, r.account_id, r.method, r.started_at, r.finished_at, i.public_id AS invitation_public_id, i.created_by AS issuer_account_id, i.code_ciphertext, i.code_nonce, i.key_version, i.reserved_username, i.note FROM invitation_redemptions r JOIN invitations i ON i.id = r.invitation_id WHERE r.status = 'completed' AND r.account_id IS NOT NULL ORDER BY COALESCE(r.finished_at, r.started_at) ASC, r.id ASC"
    ).fetchall()
    code_cache: dict[int, str] = {}
    results: list[dict[str, Any]] = []
    for row in rows:
        iid = int(row["invitation_id"])
        code_str = code_cache.get(iid)
        if code_str is None:
            try:
                raw_code = sec.decrypt(row["code_ciphertext"], row["code_nonce"], aad=f"invitation|{row['invitation_public_id']}", key_version=row["key_version"])
            except SecretDecryptionError:
                raw_code = sec.decrypt(row["code_ciphertext"], row["code_nonce"], aad=f"invitation|{iid}", key_version=row["key_version"])
            code_str = raw_code.decode("utf-8")
            code_cache[iid] = code_str
        method, idp_entry = split_redemption_method(str(row["method"]))
        results.append({
            "redemption_id": int(row["redemption_id"]),
            "invitation_id": iid,
            "invitation_public_id": ids.format_public_id(row["invitation_public_id"]),
            "invite_code": code_str,
            "issuer_account_id": int(row["issuer_account_id"]),
            "account_id": int(row["account_id"]),
            "method": method,
            "idp_entry": idp_entry,
            "joined_at": float(row["finished_at"] if row["finished_at"] is not None else row["started_at"]),
            "reserved_username": row["reserved_username"],
            "note": row["note"] or "",
        })
    return results


def prune_stale_redemptions(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
    stale_seconds: float = 600.0,
) -> int:
    """10분 이상 pending 상태인 redemptions를 failed로 정리하고 uses_count를 복원한다."""
    ts = time.time() if now is None else now
    cutoff = ts - stale_seconds
    rows = conn.execute(
        "SELECT id, invitation_id FROM invitation_redemptions WHERE status='pending' AND started_at <= ?",
        (cutoff,),
    ).fetchall()
    if not rows:
        return 0
    with conn:
        for r in rows:
            redemption_id, inv_id = int(r[0]), int(r[1])
            conn.execute("UPDATE invitations SET uses_count = max(0, uses_count - 1) WHERE id=?", (inv_id,))
            conn.execute("UPDATE invitation_redemptions SET status='failed', finished_at=? WHERE id=?", (ts, redemption_id))
    return len(rows)


# --- 외부 IdP 및 OIDC 상태 (설계 §12, §13.3, P5 L5-b) --------------------------------

# `rauthy_gate`: the sign-in round trip after a JIT `rauthy_admin` grant. Rauthy copies the roles of the user into its session only at a sign-in, so the session of the browser gets the new role only through this round trip.
OidcPurpose = Literal["login", "link", "signup", "reauth", "setup", "rauthy_gate"]


@dataclass(frozen=True, slots=True)
class OidcStateRecord:
    key: str
    provider_id: str
    state: str
    nonce: str
    code_verifier: str
    purpose: OidcPurpose
    invitation_id: int | None
    account_id: int | None
    expires_at: float


@dataclass(frozen=True, slots=True)
class AccountIdentityRecord:
    iss: str
    sub: str
    account_id: int
    provider_id: str
    linked_at: float
    last_login_at: float | None
    created_account: bool


class OidcStateError(Exception):
    """Base error for OIDC state operations."""


class OidcStateNotFoundError(OidcStateError):
    """State record does not exist or expired."""


class OidcStateMismatchError(OidcStateError):
    """State parameter does not match recorded state."""


class IdentityAlreadyLinkedError(Exception):
    """(iss, sub) identity is already linked to an account."""


class IdentityUnlinkForbiddenError(Exception):
    """Cannot unlink the only remaining authentication credential."""


def save_oidc_state(
    conn: sqlite3.Connection,
    *,
    key: str,
    provider_id: str,
    state: str,
    nonce: str,
    code_verifier: str,
    purpose: OidcPurpose,
    invitation_id: int | None = None,
    account_id: int | None = None,
    expires_at: float,
) -> None:
    """단기 OIDC 교환 상태(10분 수명)를 저장한다."""
    with conn:
        conn.execute(
            """
            INSERT INTO oidc_states (
                key, provider_id, state, nonce, code_verifier,
                purpose, invitation_id, account_id, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (key, provider_id, state, nonce, code_verifier, purpose, invitation_id, account_id, expires_at),
        )


def consume_oidc_state(
    conn: sqlite3.Connection,
    *,
    key: str,
    state: str,
    now: float | None = None,
) -> OidcStateRecord:
    """OIDC 상태를 원자적으로 조회하고 즉시 삭제하여 재생 공격을 방지한다."""
    ts = time.time() if now is None else now
    nested = conn.in_transaction
    if not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """
            SELECT key, provider_id, state, nonce, code_verifier,
                   purpose, invitation_id, account_id, expires_at
            FROM oidc_states WHERE key = ?
            """,
            (key,),
        ).fetchone()
        if row is None:
            if not nested and conn.in_transaction:
                conn.rollback()
            raise OidcStateNotFoundError("State not found")
        if float(row["expires_at"]) <= ts:
            conn.execute("DELETE FROM oidc_states WHERE key = ?", (key,))
            if not nested and conn.in_transaction:
                conn.commit()
            raise OidcStateNotFoundError("State expired")
        if not hmac.compare_digest(str(row["state"]), str(state)):
            conn.execute("DELETE FROM oidc_states WHERE key = ?", (key,))
            if not nested and conn.in_transaction:
                conn.commit()
            raise OidcStateMismatchError("State mismatch")
        cur = conn.execute("DELETE FROM oidc_states WHERE key = ?", (key,))
        if cur.rowcount != 1:
            if not nested and conn.in_transaction:
                conn.rollback()
            raise OidcStateNotFoundError("State not found")
        if not nested and conn.in_transaction:
            conn.commit()
    except BaseException:
        if not nested and conn.in_transaction:
            conn.rollback()
        raise

    return OidcStateRecord(
        key=str(row["key"]),
        provider_id=str(row["provider_id"]),
        state=str(row["state"]),
        nonce=str(row["nonce"]),
        code_verifier=str(row["code_verifier"]),
        purpose=str(row["purpose"]),  # type: ignore[assignment]
        invitation_id=int(row["invitation_id"]) if row["invitation_id"] is not None else None,
        account_id=int(row["account_id"]) if row["account_id"] is not None else None,
        expires_at=float(row["expires_at"]),
    )


def prune_stale_oidc_states(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
) -> int:
    """만료된 OIDC state 행을 정리한다."""
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute("DELETE FROM oidc_states WHERE expires_at <= ?", (ts,))
    return int(cur.rowcount)


def link_account_identity(
    conn: sqlite3.Connection,
    *,
    iss: str,
    sub: str,
    account_id: int,
    provider_id: str,
    created_account: bool,
    now: float | None = None,
) -> None:
    """외부 신원(iss, sub)을 계정에 연결한다. 이미 연결되어 있으면 IdentityAlreadyLinkedError 발생. `created_account`는 계정을 만든 IdP 가입이 이 연결을 만들 때만 True다(완성 설계 XA1)."""
    ts = time.time() if now is None else now
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO account_identities (iss, sub, account_id, provider_id, linked_at, last_login_at, created_account)
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (iss, sub, account_id, provider_id, ts, 1 if created_account else 0),
            )
    except sqlite3.IntegrityError as exc:
        raise IdentityAlreadyLinkedError(f"Identity ({iss}, {sub}) is already linked") from exc


def _identity_record(row: sqlite3.Row) -> AccountIdentityRecord:
    return AccountIdentityRecord(
        iss=str(row["iss"]),
        sub=str(row["sub"]),
        account_id=int(row["account_id"]),
        provider_id=str(row["provider_id"]),
        linked_at=float(row["linked_at"]),
        last_login_at=float(row["last_login_at"]) if row["last_login_at"] is not None else None,
        created_account=bool(row["created_account"]),
    )


def _find_identity_row(
    conn: sqlite3.Connection,
    *,
    iss: str,
    sub: str,
) -> sqlite3.Row | None:
    """Find an identity row by exact iss first, then by its trailing-slash sibling."""
    row = conn.execute(
        """
        SELECT iss, sub, account_id, provider_id, linked_at, last_login_at, created_account
        FROM account_identities WHERE iss = ? AND sub = ?
        """,
        (iss, sub),
    ).fetchone()
    if row is not None:
        return row
    key = issuer_key(iss)
    if not key:
        return None
    for candidate in (key, f"{key}/"):
        if candidate == iss:
            continue
        row = conn.execute(
            """
            SELECT iss, sub, account_id, provider_id, linked_at, last_login_at, created_account
            FROM account_identities WHERE iss = ? AND sub = ?
            """,
            (candidate, sub),
        ).fetchone()
        if row is not None:
            return row
    return None


def find_account_identity(
    conn: sqlite3.Connection,
    *,
    iss: str,
    sub: str,
) -> AccountIdentityRecord | None:
    """Return the linked account identity for (iss, sub), matching exact iss first or its trailing-slash sibling."""
    row = _find_identity_row(conn, iss=iss, sub=sub)
    if row is None:
        return None
    return _identity_record(row)


def list_account_identities(
    conn: sqlite3.Connection,
    *,
    account_id: int,
) -> list[AccountIdentityRecord]:
    """계정에 연결된 모든 외부 신원 목록을 반환한다."""
    rows = conn.execute(
        """
        SELECT iss, sub, account_id, provider_id, linked_at, last_login_at, created_account
        FROM account_identities WHERE account_id = ?
        ORDER BY linked_at ASC
        """,
        (account_id,),
    ).fetchall()
    return [_identity_record(r) for r in rows]


def prune_expired_idp_rows(conn: sqlite3.Connection, *, now: float | None = None) -> int:
    """Delete the expired rows of `idp_sessions`, `idp_logout_jti`, and `idp_pending_signups`. Return the number of deleted rows."""
    ts = time.time() if now is None else now
    with conn:
        sessions = conn.execute("DELETE FROM idp_sessions WHERE expires_at <= ?", (ts,))
        jti = conn.execute("DELETE FROM idp_logout_jti WHERE expires_at <= ?", (ts,))
        pending = conn.execute("DELETE FROM idp_pending_signups WHERE expires_at <= ?", (ts,))
    return int(sessions.rowcount) + int(jti.rowcount) + int(pending.rowcount)


# The tables that hold sign-in data of one account. A purge deletes the rows of the account in each of them (completion design XI2, finding XF2).
_ACCOUNT_SIGN_IN_TABLES: tuple[str, ...] = ("account_identities", "account_passwords", "idp_sessions", "idp_account_grants")


def delete_account_sign_in_rows(conn: sqlite3.Connection, account_id: int) -> dict[str, int]:
    """Delete the links, the password, the IdP session records, the IdP grant, and the email record of one account. Return the number of deleted rows for each table."""
    deleted: dict[str, int] = {}
    with conn:
        for table in _ACCOUNT_SIGN_IN_TABLES:
            deleted[table] = int(conn.execute(f"DELETE FROM {table} WHERE account_id = ?", (account_id,)).rowcount)
        conn.execute("DELETE FROM account_emails WHERE account_id = ?", (account_id,))
        # A link flow that the account started before the purge must not write a new link after it.
        conn.execute("DELETE FROM oidc_states WHERE account_id = ?", (account_id,))
    return deleted


def list_sign_in_account_ids(conn: sqlite3.Connection) -> set[int]:
    """Return each account ID that has a row in one of the sign-in tables or account_emails."""
    account_ids: set[int] = set()
    for table in (*_ACCOUNT_SIGN_IN_TABLES, "account_emails"):
        account_ids.update(int(r[0]) for r in conn.execute(f"SELECT DISTINCT account_id FROM {table}"))
    return account_ids


EmailRejectReason = Literal["empty", "invalid_syntax", "reserved_domain", "too_long"]

EMAIL_MAX_LENGTH = 254
_EMAIL_LOCAL_PART_RE = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_EMAIL_EXAMPLE_EXACT = frozenset({"example", "example.com", "example.org", "example.net"})
_EMAIL_EXAMPLE_SUFFIXES = (".example", ".example.com", ".example.org", ".example.net")
_EMAIL_INVALID_EXACT = frozenset({"invalid", "localhost"})
_EMAIL_INVALID_SUFFIXES = (".invalid", ".localhost")


class EmailValidationError(ValueError):
    """Raised when an account email fails normalization or validation."""

    def __init__(self, reason: EmailRejectReason, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason: EmailRejectReason = reason


@dataclass(frozen=True, slots=True)
class AccountEmailRecord:
    account_id: int
    email: str
    source: str
    rauthy_synced: bool
    updated_at: float


def normalize_and_validate_email(raw: str, *, allow_reserved_invalid: bool = False, allow_example_domains: bool = False) -> str:
    """Strip outer whitespace, lowercase, enforce ASCII/syntax/length <= 254, and reject RFC 2606 reserved domains unless allowed."""
    if not isinstance(raw, str):
        raise EmailValidationError("empty" if raw is None else "invalid_syntax")
    cleaned = raw.strip()
    if not cleaned:
        raise EmailValidationError("empty")
    if len(cleaned) > EMAIL_MAX_LENGTH:
        raise EmailValidationError("too_long")
    if not cleaned.isascii():
        raise EmailValidationError("invalid_syntax")
    normalized = cleaned.lower()
    if normalized.count("@") != 1:
        raise EmailValidationError("invalid_syntax")
    local, domain = normalized.split("@", 1)
    if not local or len(local) > 64 or _EMAIL_LOCAL_PART_RE.fullmatch(local) is None:
        raise EmailValidationError("invalid_syntax")
    if not domain:
        raise EmailValidationError("invalid_syntax")
    if not allow_reserved_invalid:
        if domain in _EMAIL_INVALID_EXACT or domain.endswith(_EMAIL_INVALID_SUFFIXES):
            raise EmailValidationError("reserved_domain")
        if not allow_example_domains and (domain in _EMAIL_EXAMPLE_EXACT or domain.endswith(_EMAIL_EXAMPLE_SUFFIXES)):
            raise EmailValidationError("reserved_domain")
    if "." not in domain:
        raise EmailValidationError("invalid_syntax")
    labels = domain.split(".")
    if any(not label or _EMAIL_DOMAIN_LABEL_RE.fullmatch(label) is None for label in labels):
        raise EmailValidationError("invalid_syntax")
    if len(labels[-1]) < 2 or labels[-1].isdigit():
        raise EmailValidationError("invalid_syntax")
    return normalized


def _email_record(row: sqlite3.Row | tuple[Any, ...]) -> AccountEmailRecord:
    return AccountEmailRecord(
        account_id=int(row[0]),
        email=str(row[1]),
        source=str(row[2]),
        rauthy_synced=bool(row[3]),
        updated_at=float(row[4]),
    )


def get_account_email(conn: sqlite3.Connection, account_id: int) -> AccountEmailRecord | None:
    """Return the stored email record for `account_id`, or None if absent."""
    row = conn.execute(
        "SELECT account_id, email, source, rauthy_synced, updated_at FROM account_emails WHERE account_id = ?",
        (account_id,),
    ).fetchone()
    if row is None:
        return None
    return _email_record(row)


def list_account_emails(conn: sqlite3.Connection) -> dict[int, AccountEmailRecord]:
    """Return all stored account email records keyed by `account_id`."""
    rows = conn.execute(
        "SELECT account_id, email, source, rauthy_synced, updated_at FROM account_emails ORDER BY account_id ASC"
    ).fetchall()
    return {int(row[0]): _email_record(row) for row in rows}


def set_account_email(
    conn: sqlite3.Connection,
    account_id: int,
    email: str,
    *,
    source: str,
    rauthy_synced: bool = False,
    now: float | None = None,
    allow_reserved_invalid: bool = False,
    allow_example_domains: bool = False,
) -> AccountEmailRecord:
    """Validate and upsert the email record for `account_id`."""
    normalized = normalize_and_validate_email(email, allow_reserved_invalid=allow_reserved_invalid, allow_example_domains=allow_example_domains)
    clean_source = str(source or "").strip() or "self_update"
    ts = time.time() if now is None else float(now)
    with conn:
        conn.execute(
            """
            INSERT INTO account_emails (account_id, email, source, rauthy_synced, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                email=excluded.email,
                source=excluded.source,
                rauthy_synced=excluded.rauthy_synced,
                updated_at=excluded.updated_at
            """,
            (account_id, normalized, clean_source, 1 if rauthy_synced else 0, ts),
        )
    return AccountEmailRecord(
        account_id=int(account_id),
        email=normalized,
        source=clean_source,
        rauthy_synced=bool(rauthy_synced),
        updated_at=ts,
    )


def delete_account_email(conn: sqlite3.Connection, account_id: int) -> None:
    """Delete the stored email record for `account_id`, if present."""
    with conn:
        conn.execute("DELETE FROM account_emails WHERE account_id = ?", (account_id,))


def issuer_key(issuer: str) -> str:
    """The form of an issuer for a comparison: Claire ignores a `/` at the end, as the ID token check does."""
    return issuer.rstrip("/")


def served_issuer(entry: "IdpProviderMeta") -> str:
    """The issuer of the links that an IdP entry serves, in `issuer_key` form."""
    return issuer_key(entry.issuer or "")


def managing_idp_entry(conn: sqlite3.Connection, data_dir: Path | str, account_id: int) -> "IdpProviderMeta | None":
    """The IdP entry that manages the sign-in of an account (owner decision XD4, design choices XA1 and XA2), or None.

    An account is managed when an IdP signup created it (a link with `created_account = 1`) and the IdP entry that serves that link has `trusted_signup = true` now. For such an account the IdP is the only way to sign in: the password sign-in, the password step-up, and the password change refuse it, and its origin link cannot be removed. The rule applies at use time: Claire does not delete a stored password, so the rule ends when the administrator turns the trust off. An account that `/setup` or a local signup made is never managed.
    """
    origin_links = [identity for identity in list_account_identities(conn, account_id=account_id) if identity.created_account]
    if not origin_links:
        return None
    if _idp_entries_file_unreadable(data_dir):
        # Claire cannot tell if the IdP entry is trusted now. For an account that an IdP signup created, the safe answer is "managed": a damaged file must not make a stored password usable.
        origin = origin_links[0]
        log.warning("The IdP entry file is not readable: account %d, which an IdP signup created, stays limited to its IdP sign-in.", account_id)
        return IdpProviderMeta(id=origin.provider_id, type="oidc", display_name=origin.provider_id, client_id="", enabled=False, allow_signup=False, issuer=origin.iss, trusted_signup=True)
    origin_issuers = {issuer_key(identity.iss) for identity in origin_links}
    for entry in load_idp_providers(data_dir):
        if entry.trusted_signup and served_issuer(entry) in origin_issuers:
            return entry
    return None


def _idp_entries_file_unreadable(data_dir: Path | str) -> bool:
    """True when `idp_providers.json` exists and is not a JSON object with a `providers` list."""
    path = Path(data_dir) / "auth" / "idp_providers.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(data, dict) and isinstance(data.get("providers"), list))


def usable_password(conn: sqlite3.Connection, data_dir: Path | str, account_id: int) -> bool:
    """True when the account can use a password: it has one, and no IdP entry manages its sign-in (XD4)."""
    return has_password(conn, account_id) and managing_idp_entry(conn, data_dir, account_id) is None


def linked_account_ids_by_issuer(conn: sqlite3.Connection) -> dict[str, set[int]]:
    """Return the IDs of the accounts that have a link, for each issuer (`issuer_key` form). A sign-in finds a link by `(iss, sub)`, so the issuer, not the stored IdP entry ID, tells which IdP entry serves a link."""
    accounts: dict[str, set[int]] = {}
    for row in conn.execute("SELECT iss, account_id FROM account_identities"):
        accounts.setdefault(issuer_key(str(row[0])), set()).add(int(row[1]))
    return accounts


class _OrphanedIssuerGroup(TypedDict):
    issuers: set[str]
    accounts: set[int]
    identities: int
    provider_ids: set[str]


def orphaned_issuer_summaries(conn: sqlite3.Connection, entries: list["IdpProviderMeta"]) -> list[dict[str, Any]]:
    """Summarize stored identities whose issuer key is not served by any configured IdP entry."""
    active_keys = {served_issuer(entry) for entry in entries}
    groups: dict[str, _OrphanedIssuerGroup] = {}
    for row in conn.execute("SELECT iss, account_id, provider_id FROM account_identities"):
        stored_iss = str(row[0])
        key = issuer_key(stored_iss)
        if key in active_keys:
            continue
        group = groups.get(key)
        if group is None:
            new_group: _OrphanedIssuerGroup = {"issuers": set(), "accounts": set(), "identities": 0, "provider_ids": set()}
            groups[key] = new_group
            group = new_group
        group["issuers"].add(stored_iss)
        group["accounts"].add(int(row[1]))
        group["identities"] += 1
        group["provider_ids"].add(str(row[2]))
    summaries = [
        {
            "issuer": sorted(group["issuers"])[0],
            "linked_accounts": len(group["accounts"]),
            "identities": group["identities"],
            "provider_ids": sorted(group["provider_ids"]),
        }
        for group in groups.values()
    ]
    summaries.sort(key=lambda item: item["issuer"])
    return summaries


class IdpIssuerMigrationConflictError(ValueError):
    """Raised when migrating an IdP issuer would collide with an existing identity at the target issuer."""

    def __init__(self, conflicts: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> None:
        self.conflicts: tuple[dict[str, Any], ...] = tuple(conflicts)
        self.conflict_count: int = len(self.conflicts)
        super().__init__(f"issuer_migration_conflict: {self.conflict_count} conflicting identity row(s)")


@dataclass(frozen=True, slots=True)
class IdpIssuerMigrationResult:
    from_issuer: str
    to_issuer: str
    provider_id: str
    migrated_identities: int
    affected_accounts: int
    cleared_grants: int
    updated_suspended_grants: int
    ended_sessions: int
    dry_run: bool


def migrate_idp_issuer(
    conn: sqlite3.Connection,
    *,
    from_issuer: str,
    to_issuer: str,
    target_provider_id: str,
    delete_sessions: Callable[[list[str]], None] | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> IdpIssuerMigrationResult:
    """Repoint identities, suspended grants, and sessions from `from_issuer` to `to_issuer` for the same IdP."""
    _ = now
    src = from_issuer.strip()
    dst = to_issuer.strip()
    from_key = issuer_key(src)
    to_key = issuer_key(dst)
    if not from_key or not to_key:
        raise ValueError("invalid_issuer")
    if from_key == to_key:
        raise ValueError("same_issuer")

    nested = conn.in_transaction
    if not dry_run and not nested:
        conn.execute("BEGIN IMMEDIATE")
    try:
        all_identities = conn.execute("SELECT iss, sub, account_id FROM account_identities").fetchall()
        source_rows: list[tuple[str, str, int]] = []
        target_by_sub: dict[str, int] = {}
        for row in all_identities:
            row_iss = str(row["iss"])
            row_sub = str(row["sub"])
            row_account_id = int(row["account_id"])
            row_key = issuer_key(row_iss)
            if row_key == from_key:
                source_rows.append((row_iss, row_sub, row_account_id))
            elif row_key == to_key:
                target_by_sub[row_sub] = row_account_id

        if not source_rows:
            if not dry_run and not nested and conn.in_transaction:
                conn.rollback()
            return IdpIssuerMigrationResult(
                from_issuer=src,
                to_issuer=dst,
                provider_id=target_provider_id,
                migrated_identities=0,
                affected_accounts=0,
                cleared_grants=0,
                updated_suspended_grants=0,
                ended_sessions=0,
                dry_run=dry_run,
            )

        conflicts: list[dict[str, Any]] = []
        seen_src_subs: dict[str, int] = {}
        for _row_iss, row_sub, row_account_id in source_rows:
            if row_sub in target_by_sub:
                conflicts.append({"sub": row_sub, "account_id": row_account_id, "existing_account_id": target_by_sub[row_sub]})
            elif row_sub in seen_src_subs:
                conflicts.append({"sub": row_sub, "account_id": row_account_id, "existing_account_id": seen_src_subs[row_sub]})
            else:
                seen_src_subs[row_sub] = row_account_id
        if conflicts:
            if not dry_run and not nested and conn.in_transaction:
                conn.rollback()
            raise IdpIssuerMigrationConflictError(conflicts)

        session_nonces = [
            str(row["session_nonce"])
            for row in conn.execute("SELECT session_nonce, iss FROM idp_sessions")
            if issuer_key(str(row["iss"])) == from_key
        ]

        clear_grant_accounts: list[int] = []
        update_grant_accounts: list[int] = []
        for row in conn.execute("SELECT account_id, iss, suspended_by_idp_at FROM idp_account_grants"):
            if issuer_key(str(row["iss"])) != from_key:
                continue
            if row["suspended_by_idp_at"] is None:
                clear_grant_accounts.append(int(row["account_id"]))
            else:
                update_grant_accounts.append(int(row["account_id"]))

        result = IdpIssuerMigrationResult(
            from_issuer=src,
            to_issuer=dst,
            provider_id=target_provider_id,
            migrated_identities=len(source_rows),
            affected_accounts=len({account_id for _row_iss, _row_sub, account_id in source_rows}),
            cleared_grants=len(clear_grant_accounts),
            updated_suspended_grants=len(update_grant_accounts),
            ended_sessions=len(session_nonces),
            dry_run=dry_run,
        )
        if dry_run:
            return result

        conn.executemany(
            "UPDATE account_identities SET iss = ?, provider_id = ? WHERE iss = ? AND sub = ?",
            [(dst, target_provider_id, row_iss, row_sub) for row_iss, row_sub, _account_id in source_rows],
        )
        if clear_grant_accounts:
            conn.executemany(
                "DELETE FROM idp_account_grants WHERE account_id = ?",
                [(account_id,) for account_id in clear_grant_accounts],
            )
        if update_grant_accounts:
            conn.executemany(
                "UPDATE idp_account_grants SET iss = ?, provider_id = ?, last_check_result = NULL WHERE account_id = ?",
                [(dst, target_provider_id, account_id) for account_id in update_grant_accounts],
            )
        if session_nonces:
            if delete_sessions is not None:
                delete_sessions(session_nonces)
            conn.executemany(
                "DELETE FROM idp_sessions WHERE session_nonce = ?",
                [(nonce,) for nonce in session_nonces],
            )
        if not nested:
            conn.commit()
        return result
    except BaseException:
        if not dry_run and not nested and conn.in_transaction:
            conn.rollback()
        raise


@dataclass(frozen=True, slots=True)
class IdpSessionRecord:
    """The IdP side of one browser session that came from a sign-in through an IdP entry (completion design XA7)."""

    session_nonce: str
    account_id: int
    provider_id: str
    iss: str
    sub: str
    sid: str | None
    id_token: str


def record_idp_session(conn: sqlite3.Connection, *, session_nonce: str, account_id: int, provider_id: str, iss: str, sub: str, sid: str | None, id_token: str, expires_at: float, now: float | None = None) -> None:
    """Record the IdP session of a new browser session. `session_nonce` is `auth_sessions.nonce` in claire.db. `id_token` is the `id_token_hint` of the RP-initiated logout; it is empty for an IdP entry with no ID token (GitHub)."""
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO idp_sessions (session_nonce, account_id, provider_id, iss, sub, sid, id_token, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_nonce, account_id, provider_id, iss, sub, sid, id_token, time.time() if now is None else now, expires_at),
        )


def get_idp_session(conn: sqlite3.Connection, session_nonce: str) -> IdpSessionRecord | None:
    """The IdP session record of one browser session. None when the session did not come from an IdP sign-in."""
    row = conn.execute("SELECT session_nonce, account_id, provider_id, iss, sub, sid, id_token FROM idp_sessions WHERE session_nonce = ?", (session_nonce,)).fetchone()
    if row is None:
        return None
    return IdpSessionRecord(session_nonce=str(row[0]), account_id=int(row[1]), provider_id=str(row[2]), iss=str(row[3]), sub=str(row[4]), sid=None if row[5] is None else str(row[5]), id_token=str(row[6]))


def delete_idp_session(conn: sqlite3.Connection, session_nonce: str) -> None:
    with conn:
        conn.execute("DELETE FROM idp_sessions WHERE session_nonce = ?", (session_nonce,))


def transfer_idp_session_nonce(conn: sqlite3.Connection, old_nonce: str, new_nonce: str) -> None:
    """Update session_nonce when a browser session is rotated during /setup finalization."""
    with conn:
        conn.execute("UPDATE idp_sessions SET session_nonce = ? WHERE session_nonce = ?", (new_nonce, old_nonce))


def apply_logout_token(conn: sqlite3.Connection, *, provider_id: str, iss: str, jti: str, jti_expires_at: float, sid: str | None, sub: str | None, linked_account_id: int | None, delete_sessions: Callable[[list[str]], None]) -> list[tuple[str, int]] | None:
    """Apply one verified logout token in one auth.db transaction. Return `(session_nonce, account_id)` of each IdP session record that it ended, or None when this issuer already sent this `jti` (replay).

    With `sid`: the records of this IdP entry with that IdP session ID, and those of the same `sub` with no recorded session ID. With no `sid`: the records of this IdP entry with that `sub`, and those of the linked account. `delete_sessions` deletes the browser sessions in claire.db; it runs inside the transaction, before the records go, so an error there keeps the records and the `jti` free, and the IdP can send the token again.
    """
    if conn.in_transaction:
        raise RuntimeError("apply_logout_token needs its own transaction boundary")
    conn.execute("BEGIN IMMEDIATE")
    try:
        try:
            conn.execute("INSERT INTO idp_logout_jti (iss, jti, expires_at) VALUES (?, ?, ?)", (iss, jti, jti_expires_at))
        except sqlite3.IntegrityError:
            conn.rollback()
            return None
        if sid is not None:
            # The sessions of that IdP session, and the sessions of the same identity at this entry that have no recorded `sid`: Claire cannot tell if the logout names them, so it ends them (owner principle OP5, XM11).
            rows = conn.execute("SELECT session_nonce, account_id FROM idp_sessions WHERE provider_id = ? AND (sid = ? OR (sid IS NULL AND sub = ?))", (provider_id, sid, sub)).fetchall()
        else:
            rows = conn.execute("SELECT session_nonce, account_id FROM idp_sessions WHERE provider_id = ? AND (sub = ? OR account_id = ?)", (provider_id, sub, linked_account_id)).fetchall()
        ended = [(str(r[0]), int(r[1])) for r in rows]
        if ended:
            delete_sessions([nonce for nonce, _account_id in ended])
            conn.executemany("DELETE FROM idp_sessions WHERE session_nonce = ?", [(nonce,) for nonce, _account_id in ended])
        conn.commit()
        return ended
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise


def _pending_signup_aad(key: str) -> str:
    return f"claire:idp_pending_signup:{key}"


def save_pending_signup(conn: sqlite3.Connection, key: str, data: dict[str, Any], *, expires_at: float, secret_service: SecretService) -> None:
    """Keep the tokens of an IdP sign-in (ID token, session ID, refresh token) for the short time between the callback and the submit of the signup form, encrypted. They are too large for a cookie, and they must not leave the server."""
    encrypted = secret_service.encrypt(json.dumps(data, separators=(",", ":")), _pending_signup_aad(key))
    with conn:
        conn.execute("INSERT INTO idp_pending_signups (key, ciphertext, nonce, key_version, expires_at) VALUES (?, ?, ?, ?, ?)", (key, encrypted.ciphertext, encrypted.nonce, encrypted.key_version, expires_at))


def read_pending_signup(conn: sqlite3.Connection, key: str, *, secret_service: SecretService, now: float | None = None) -> dict[str, Any] | None:
    """The tokens that `save_pending_signup` kept, or None when the row is gone, expired, or not readable."""
    row = conn.execute("SELECT ciphertext, nonce, key_version, expires_at FROM idp_pending_signups WHERE key = ?", (key,)).fetchone()
    if row is None or float(row[3]) <= (time.time() if now is None else now):
        return None
    try:
        data = json.loads(secret_service.decrypt(bytes(row[0]), bytes(row[1]), _pending_signup_aad(key), int(row[2])).decode("utf-8"))
    except (SecretDecryptionError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def delete_pending_signup(conn: sqlite3.Connection, key: str) -> None:
    with conn:
        conn.execute("DELETE FROM idp_pending_signups WHERE key = ?", (key,))


@dataclass(frozen=True, slots=True)
class IdpAccountGrant:
    """The grant of one account created through an IdP (completion design XA13): the refresh token of an `oidc` IdP entry, or the access token of a `github` entry, and the state of the status check."""

    account_id: int
    provider_id: str
    iss: str
    sub: str
    token: str | None
    updated_at: float
    last_check_at: float | None
    last_check_result: str | None
    suspended_by_idp_at: float | None


def _idp_grant_aad(account_id: int) -> str:
    return f"claire:idp_account_grant:{account_id}"


def store_idp_account_grant(conn: sqlite3.Connection, *, account_id: int, provider_id: str, iss: str, sub: str, token: str, secret_service: SecretService, now: float | None = None) -> None:
    """Store the newest grant of an account created through an IdP, encrypted. The check state of the row stays."""
    encrypted = secret_service.encrypt(token, _idp_grant_aad(account_id))
    ts = time.time() if now is None else now
    with conn:
        conn.execute(
            "INSERT INTO idp_account_grants (account_id, provider_id, iss, sub, ciphertext, nonce, key_version, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(account_id) DO UPDATE SET provider_id=excluded.provider_id, iss=excluded.iss, sub=excluded.sub, ciphertext=excluded.ciphertext, nonce=excluded.nonce, key_version=excluded.key_version, updated_at=excluded.updated_at",
            (account_id, provider_id, iss, sub, encrypted.ciphertext, encrypted.nonce, encrypted.key_version, ts),
        )


def get_idp_account_grant(conn: sqlite3.Connection, account_id: int, *, secret_service: SecretService | None) -> IdpAccountGrant | None:
    """The grant row of an account. With `secret_service`, `token` is the decrypted token (None when the stored value cannot be decrypted); without it, `token` is None."""
    row = conn.execute("SELECT account_id, provider_id, iss, sub, ciphertext, nonce, key_version, updated_at, last_check_at, last_check_result, suspended_by_idp_at FROM idp_account_grants WHERE account_id = ?", (account_id,)).fetchone()
    if row is None:
        return None
    token: str | None = None
    if secret_service is not None:
        try:
            token = secret_service.decrypt(bytes(row[4]), bytes(row[5]), _idp_grant_aad(account_id), int(row[6])).decode("utf-8")
        except SecretDecryptionError:
            token = None
    return IdpAccountGrant(account_id=int(row[0]), provider_id=str(row[1]), iss=str(row[2]), sub=str(row[3]), token=token, updated_at=float(row[7]), last_check_at=None if row[8] is None else float(row[8]), last_check_result=None if row[9] is None else str(row[9]), suspended_by_idp_at=None if row[10] is None else float(row[10]))


def list_idp_account_grants(conn: sqlite3.Connection) -> list[IdpAccountGrant]:
    """Each grant row, with no token."""
    rows = conn.execute("SELECT account_id FROM idp_account_grants ORDER BY account_id").fetchall()
    return [grant for grant in (get_idp_account_grant(conn, int(r[0]), secret_service=None) for r in rows) if grant is not None]


def record_idp_grant_check(conn: sqlite3.Connection, account_id: int, result: str, *, now: float | None = None) -> None:
    """Record the result of one status check: `ok`, `invalid_grant`, or `error:<code>`."""
    with conn:
        conn.execute("UPDATE idp_account_grants SET last_check_at = ?, last_check_result = ? WHERE account_id = ?", (time.time() if now is None else now, result, account_id))


def set_idp_grant_suspended(conn: sqlite3.Connection, account_id: int, suspended_at: float | None) -> None:
    """Set (XA15) or clear (XA16) the time at which Claire suspended the account because the IdP refused its grant."""
    with conn:
        conn.execute("UPDATE idp_account_grants SET suspended_by_idp_at = ? WHERE account_id = ?", (suspended_at, account_id))


def accounts_created_through_idp(conn: sqlite3.Connection) -> list[AccountIdentityRecord]:
    """The origin link (`created_account = 1`) of each account that an IdP signup created."""
    rows = conn.execute("SELECT iss, sub, account_id, provider_id, linked_at, last_login_at, created_account FROM account_identities WHERE created_account = 1 ORDER BY account_id, linked_at").fetchall()
    return [_identity_record(r) for r in rows]


def origin_idp_entries(conn: sqlite3.Connection) -> dict[int, str]:
    """For each account that an IdP signup created: the IdP entry ID of its origin link (`created_account = 1`)."""
    return {int(r[0]): str(r[1]) for r in conn.execute("SELECT account_id, provider_id FROM account_identities WHERE created_account = 1 ORDER BY linked_at DESC")}


def record_identity_login(
    conn: sqlite3.Connection,
    *,
    iss: str,
    sub: str,
    now: float | None = None,
) -> None:
    """Record the last login time for (iss, sub), matching exact iss first or its trailing-slash sibling."""
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute(
            "UPDATE account_identities SET last_login_at = ? WHERE iss = ? AND sub = ?",
            (ts, iss, sub),
        )
        if cur.rowcount == 0:
            key = issuer_key(iss)
            if key:
                for candidate in (key, f"{key}/"):
                    if candidate == iss:
                        continue
                    cur = conn.execute(
                        "UPDATE account_identities SET last_login_at = ? WHERE iss = ? AND sub = ?",
                        (ts, candidate, sub),
                    )
                    if cur.rowcount > 0:
                        break


def unlink_account_identity(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    provider_id: str,
    iss: str,
    sub: str,
) -> bool:
    """Unlink an identity, matching exact iss first or its trailing-slash sibling. Raises IdentityUnlinkForbiddenError if no other credential remains."""
    has_pw = has_password(conn, account_id)
    identities = list_account_identities(conn, account_id=account_id)
    if not has_pw and len(identities) <= 1:
        raise IdentityUnlinkForbiddenError("Cannot unlink the only authentication credential.")

    with conn:
        cur = conn.execute(
            """
            DELETE FROM account_identities
            WHERE account_id = ? AND provider_id = ? AND iss = ? AND sub = ?
            """,
            (account_id, provider_id, iss, sub),
        )
        if cur.rowcount == 0:
            key = issuer_key(iss)
            if key:
                for candidate in (key, f"{key}/"):
                    if candidate == iss:
                        continue
                    cur = conn.execute(
                        """
                        DELETE FROM account_identities
                        WHERE account_id = ? AND provider_id = ? AND iss = ? AND sub = ?
                        """,
                        (account_id, provider_id, candidate, sub),
                    )
                    if cur.rowcount > 0:
                        break
        # The grant of the status check belongs to the origin link (XA13): an account with no origin link is not an account of the IdP now.
        conn.execute("DELETE FROM idp_account_grants WHERE account_id = ? AND NOT EXISTS (SELECT 1 FROM account_identities WHERE account_id = ? AND created_account = 1)", (account_id, account_id))
    return cur.rowcount > 0


# Version of `data/auth/idp_providers.json`. Version 2 adds `trusted_signup`, `signup_claim`, and `signup_claim_values`. Version 3 adds `reauth_max_age` and `reauth_session`.
IDP_PROVIDERS_FILE_VERSION = 3
IDP_REAUTH_MAX_AGE_LIMIT = 300
IDP_REAUTH_SESSION_MODES = ("same", "new")


@dataclass(frozen=True, slots=True)
class IdpProviderMeta:
    id: str
    type: Literal["oidc"] = "oidc"
    display_name: str = ""
    client_id: str = ""
    enabled: bool = True
    allow_signup: bool = True
    issuer: str = ""
    scopes: tuple[str, ...] = ("openid", "email", "profile")
    tenant_id: str | None = None
    secret_configured: bool = False
    client_secret: str | None = None
    # Trusted signup (completion design XD1): a person that this IdP authenticates makes an account at the first sign-in, with no invitation. Off until the administrator turns it on.
    trusted_signup: bool = False
    # Claim filter of the trusted signup (XA4): the claim name and the accepted values. No claim name means every person that the IdP authenticates.
    signup_claim: str | None = None
    signup_claim_values: tuple[str, ...] = ()
    # Step-up through this IdP (completion design Section 8.2, XM4 and XM5). The administrator gives the two values for an `oidc` entry; None means "not set": no step-up through this entry.
    # `reauth_max_age`: the `max_age` of the step-up request, in seconds (Keycloak obeys 0; Authentik needs 1).
    reauth_max_age: int | None = None
    # `reauth_session`: `same` when the IdP keeps its session at a re-authentication (Keycloak), `new` when it makes a new session and sends a logout token for the old one (Authentik).
    reauth_session: str | None = None


def _idp_client_secret_aad(entry_id: str) -> str:
    return f"claire:idp_client_secret:{entry_id}"


def set_idp_client_secret(conn: sqlite3.Connection, entry_id: str, secret: str, *, secret_service: SecretService, now: float | None = None) -> None:
    """Store the client secret of one IdP entry, encrypted (completion design XD2). A stored secret of the entry is replaced."""
    encrypted = secret_service.encrypt(secret, _idp_client_secret_aad(entry_id))
    with conn:
        conn.execute(
            "INSERT INTO idp_client_secrets (provider_id, ciphertext, nonce, key_version, updated_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(provider_id) DO UPDATE SET ciphertext=excluded.ciphertext, nonce=excluded.nonce, key_version=excluded.key_version, updated_at=excluded.updated_at",
            (entry_id, encrypted.ciphertext, encrypted.nonce, encrypted.key_version, time.time() if now is None else now),
        )


def delete_idp_client_secret(conn: sqlite3.Connection, entry_id: str) -> bool:
    """Delete the stored client secret of one IdP entry. Return True when a secret was there."""
    with conn:
        return conn.execute("DELETE FROM idp_client_secrets WHERE provider_id = ?", (entry_id,)).rowcount > 0


def delete_idp_client_secrets_except(conn: sqlite3.Connection, keep_entry_ids: Iterable[str]) -> int:
    """Delete the stored client secret of each IdP entry that is not in `keep_entry_ids`: a removed entry leaves no secret for a later entry with the same ID."""
    keep = set(keep_entry_ids)
    stored = [str(r[0]) for r in conn.execute("SELECT provider_id FROM idp_client_secrets")]
    gone = [entry_id for entry_id in stored if entry_id not in keep]
    with conn:
        conn.executemany("DELETE FROM idp_client_secrets WHERE provider_id = ?", [(entry_id,) for entry_id in gone])
    return len(gone)


def idp_client_secret_entry_ids(conn: sqlite3.Connection) -> set[str]:
    """The IDs of the IdP entries that have a stored client secret."""
    return {str(r[0]) for r in conn.execute("SELECT provider_id FROM idp_client_secrets")}


def get_idp_client_secret(conn: sqlite3.Connection, entry_id: str, *, secret_service: SecretService) -> str | None:
    """The client secret of one IdP entry, or None when no secret is stored or the stored value cannot be decrypted with the master key."""
    row = conn.execute("SELECT ciphertext, nonce, key_version FROM idp_client_secrets WHERE provider_id = ?", (entry_id,)).fetchone()
    if row is None:
        return None
    try:
        return secret_service.decrypt(bytes(row[0]), bytes(row[1]), _idp_client_secret_aad(entry_id), int(row[2])).decode("utf-8")
    except SecretDecryptionError:
        log.warning("The stored client secret of the IdP entry %s cannot be decrypted. Set it again in /admin/idp.", entry_id)
        return None


def idp_secret_env_name(entry_id: str) -> str:
    """The name of the variable that held the client secret of an IdP entry before the secret moved into auth.db."""
    return f"CLAIRE_OIDC_{entry_id.upper().replace('-', '_')}_CLIENT_SECRET"


def _legacy_idp_client_secret(entry_id: str) -> str | None:
    """The client secret from the variable, else from the secret file. Only the one-time import reads them."""
    secret = os.environ.get(idp_secret_env_name(entry_id), "").strip() or None
    if secret:
        return secret
    secret_file = Path(f"/run/secrets/claire_oidc_{entry_id.lower().replace('-', '_')}_client_secret")
    try:
        return secret_file.read_text(encoding="utf-8").strip() or None if secret_file.is_file() else None
    except (OSError, UnicodeDecodeError):
        return None


IDP_SECRET_IMPORT_DONE_KEY = "idp_secret_import_done"


def import_idp_client_secrets_once(conn: sqlite3.Connection, data_dir: Path | str, *, secret_service: SecretService) -> list[str]:
    """One-time import of the client secrets from the variables and the secret files (completion design XD2, XA10). Return the IDs of the imported IdP entries.

    The import runs one time for one auth.db (`meta` key `idp_secret_import_done`). For each IdP entry with no stored secret, it stores the value of the variable, else of the file. After the import, Claire never reads them, so a secret that the administrator removed does not come back at the next start. While a variable of an entry is still set, each start logs one warning.
    """
    entry_ids = [entry.id for entry in load_idp_providers(data_dir)]
    imported: list[str] = []
    if conn.execute("SELECT 1 FROM meta WHERE key = ?", (IDP_SECRET_IMPORT_DONE_KEY,)).fetchone() is None:
        stored = idp_client_secret_entry_ids(conn)
        for entry_id in entry_ids:
            if entry_id in stored:
                continue
            legacy = _legacy_idp_client_secret(entry_id)
            if legacy:
                set_idp_client_secret(conn, entry_id, legacy, secret_service=secret_service)
                imported.append(entry_id)
        with conn:
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?, ?)", (IDP_SECRET_IMPORT_DONE_KEY, str(time.time())))
        if imported:
            log.info("Imported the client secret of %d IdP entry(ies) into auth.db: %s", len(imported), ", ".join(imported))
    still_set = sorted(idp_secret_env_name(entry_id) for entry_id in entry_ids if os.environ.get(idp_secret_env_name(entry_id), "").strip())
    if still_set:
        log.warning("Claire does not read these variables now: %s. The client secret of an IdP entry is in auth.db (set it in /admin/idp). Remove the variables from the environment.", ", ".join(still_set))
    return imported


def _stored_idp_client_secrets(data_dir: Path | str, entry_ids: list[str], *, include_secrets: bool) -> tuple[set[str], dict[str, str]]:
    """The entry IDs that have a stored client secret and, with `include_secrets`, the secrets. An auth.db that does not exist yet has none."""
    path = auth_db_path(data_dir)
    if not entry_ids or not path.is_file():
        return set(), {}
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='idp_client_secrets'").fetchone() is None:
                return set(), {}
            configured = idp_client_secret_entry_ids(conn)
            if not include_secrets or not configured:
                return configured, {}
            sec = get_secret_service(Path(data_dir) / "auth" / "master.key")
            secrets_by_id = {entry_id: secret for entry_id in entry_ids if entry_id in configured and (secret := get_idp_client_secret(conn, entry_id, secret_service=sec)) is not None}
            return configured, secrets_by_id
        finally:
            conn.close()
    except (sqlite3.Error, SecretError) as exc:
        # The list of the IdP entries (the sign-in page, the invitation page) must not fail because auth.db or the master key is not readable now.
        log.warning("The client secrets of the IdP entries are not readable now: %s", exc)
        return set(), {}


# A stored IdP entry that is not readable gives one warning for each process, not one for each request.
_WARNED_IDP_ENTRIES: set[tuple[str, str]] = set()


def _warn_idp_entry_once(path: Path, entry_id: str, message: str) -> None:
    key = (str(path), f"{entry_id}:{message}")
    if key not in _WARNED_IDP_ENTRIES:
        _WARNED_IDP_ENTRIES.add(key)
        log.warning("%s: IdP entry %s: %s", path, entry_id or "(no id)", message)


def _stored_idp_entry(item: Any, path: Path, file_version: int) -> IdpProviderMeta | None:
    """One IdP entry of the stored file, or None for an item that is not a usable entry. The read never raises and never makes an entry more open than the file says: a trusted signup with a filter that is not readable is not trusted."""
    if not isinstance(item, dict):
        return None
    entry_id = item.get("id")
    if not isinstance(entry_id, str) or not entry_id.strip():
        return None
    entry_id = entry_id.strip()
    entry_type = item.get("type")
    if entry_type == "github":
        _warn_idp_entry_once(path, entry_id, "type `github` is retired; Claire skips the entry")
        return None
    if entry_type != "oidc":
        _warn_idp_entry_once(path, entry_id, "the type is not `oidc`; Claire does not use the entry")
        return None

    def _text(name: str) -> str | None:
        value = item.get(name)
        return value if isinstance(value, str) else None

    scopes = item.get("scopes")
    allow_signup = item.get("allow_signup") is True
    trusted_signup = item.get("trusted_signup") is True and allow_signup
    signup_claim = item.get("signup_claim")
    claim_values = item.get("signup_claim_values")
    if signup_claim is None and claim_values in (None, []):
        filter_claim: str | None = None
        filter_values: tuple[str, ...] = ()
    elif isinstance(signup_claim, str) and signup_claim and isinstance(claim_values, list) and claim_values and all(isinstance(value, str) and value for value in claim_values):
        filter_claim = signup_claim
        filter_values = tuple(claim_values)
    else:
        # A filter that Claire cannot read must not become "no filter": that would let each person of the IdP sign up.
        _warn_idp_entry_once(path, entry_id, "the signup filter (`signup_claim`, `signup_claim_values`) is not readable; the trusted signup of the entry is off until the entry is saved again in /admin/idp")
        filter_claim, filter_values, trusted_signup = None, (), False
    reauth_max_age: int | None = None
    reauth_session: str | None = None
    raw_max_age, raw_session = item.get("reauth_max_age"), item.get("reauth_session")
    if file_version < 3 and raw_max_age is None and raw_session is None:
        # A file of before version 3 has no step-up settings: the entry keeps the behavior of that version (`max_age=0`, the same session). Settings that the administrator wrote into such a file by hand are read as they are.
        reauth_max_age, reauth_session = 0, "same"
    else:
        if isinstance(raw_max_age, int) and not isinstance(raw_max_age, bool) and 0 <= raw_max_age <= IDP_REAUTH_MAX_AGE_LIMIT and raw_session in IDP_REAUTH_SESSION_MODES:
            reauth_max_age, reauth_session = raw_max_age, raw_session
        elif raw_max_age is not None or raw_session is not None:
            _warn_idp_entry_once(path, entry_id, "the step-up settings (`reauth_max_age`, `reauth_session`) are not readable; the step-up through this entry is off until the entry is saved again in /admin/idp")
    return IdpProviderMeta(
        id=entry_id,
        type="oidc",
        display_name=_text("display_name") or entry_id,
        client_id=_text("client_id") or "",
        enabled=item.get("enabled") is True,
        allow_signup=allow_signup,
        issuer=_text("issuer") or "",
        scopes=tuple(scope for scope in scopes if isinstance(scope, str)) if isinstance(scopes, list) else (),
        tenant_id=_text("tenant_id") or None,
        # A version 1 file has no trusted signup fields: the function is off and has no filter.
        trusted_signup=trusted_signup,
        signup_claim=filter_claim,
        signup_claim_values=filter_values,
        reauth_max_age=reauth_max_age,
        reauth_session=reauth_session,
    )


def load_idp_providers(data_dir: Path | str, *, include_secrets: bool = False) -> list[IdpProviderMeta]:
    """Read `data/auth/idp_providers.json`. `secret_configured` and, with `include_secrets`, the client secret come from auth.db (`idp_client_secrets`). A file or an entry that is not readable gives no entry and one warning; the function does not raise."""
    path = Path(data_dir) / "auth" / "idp_providers.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _warn_idp_entry_once(path, "", "the file is not readable JSON; Claire uses no IdP entry")
        return []
    items = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(items, list):
        _warn_idp_entry_once(path, "", "the file has no `providers` list; Claire uses no IdP entry")
        return []
    raw_version = data.get("version")
    # A file with no `version` is a file of version 1. A `version` that is not an integer tells nothing: the strict rule of the newest version applies (no step-up settings from an older version).
    file_version = raw_version if isinstance(raw_version, int) and not isinstance(raw_version, bool) else 1 if raw_version is None else IDP_PROVIDERS_FILE_VERSION
    entries = [entry for entry in (_stored_idp_entry(item, path, file_version) for item in items) if entry is not None]
    configured, secrets_by_id = _stored_idp_client_secrets(data_dir, [entry.id for entry in entries], include_secrets=include_secrets)
    return [replace(entry, secret_configured=entry.id in configured, client_secret=secrets_by_id.get(entry.id) if include_secrets else None) for entry in entries]


def save_idp_providers(data_dir: Path | str, providers: list[IdpProviderMeta]) -> None:
    """비밀을 제외하고 공급자 설정을 원자적(0600)으로 저장한다."""
    target_path = Path(data_dir) / "auth" / "idp_providers.json"
    _ensure_private_dir(target_path.parent)
    payload = {
        "version": IDP_PROVIDERS_FILE_VERSION,
        "providers": [
            {
                "id": p.id,
                "type": p.type,
                "display_name": p.display_name,
                "client_id": p.client_id,
                "enabled": p.enabled,
                "allow_signup": p.allow_signup,
                "issuer": p.issuer,
                "scopes": list(p.scopes),
                "tenant_id": p.tenant_id,
                "trusted_signup": p.trusted_signup,
                "signup_claim": p.signup_claim,
                "signup_claim_values": list(p.signup_claim_values),
                "reauth_max_age": p.reauth_max_age,
                "reauth_session": p.reauth_session,
            }
            for p in providers
        ],
    }
    tmp_path = target_path.with_suffix(".tmp")
    tmp_fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target_path)


# --- Rauthy JIT admin gate (version 10) ---------------------------------------------

RAUTHY_ADMIN_GATE_TTL_SECONDS = 900.0
RAUTHY_ADMIN_GATE_HANDOFF_TTL_SECONDS = 30.0


@dataclass(frozen=True, slots=True)
class RauthyAdminGateRecord:
    id: str
    account_id: int
    session_nonce: str
    rauthy_sub: str
    created_at: float
    expires_at: float
    revoked_at: float | None
    role_revoked_at: float | None


def _hash_gate_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _gate_record_from_row(row: sqlite3.Row) -> RauthyAdminGateRecord:
    return RauthyAdminGateRecord(
        id=str(row["id"]),
        account_id=int(row["account_id"]),
        session_nonce=str(row["session_nonce"]),
        rauthy_sub=str(row["rauthy_sub"]),
        created_at=float(row["created_at"]),
        expires_at=float(row["expires_at"]),
        revoked_at=float(row["revoked_at"]) if row["revoked_at"] is not None else None,
        role_revoked_at=float(row["role_revoked_at"]) if row["role_revoked_at"] is not None else None,
    )


def create_rauthy_admin_gate(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    session_nonce: str,
    rauthy_sub: str,
    ttl_seconds: float = RAUTHY_ADMIN_GATE_TTL_SECONDS,
    handoff_ttl_seconds: float = RAUTHY_ADMIN_GATE_HANDOFF_TTL_SECONDS,
    now: float | None = None,
) -> tuple[RauthyAdminGateRecord, str]:
    """Create a time-bounded Rauthy admin gate and return `(record, raw_handoff_token)`."""
    current_ts = time.time() if now is None else now
    gate_id = secrets.token_urlsafe(18)
    raw_handoff = secrets.token_urlsafe(32)
    handoff_hash = _hash_gate_token(raw_handoff)
    expires_at = current_ts + float(ttl_seconds)
    handoff_expires_at = min(expires_at, current_ts + float(handoff_ttl_seconds))
    with conn:
        conn.execute(
            """
            INSERT INTO rauthy_admin_gates (
                id, account_id, session_nonce, rauthy_sub,
                handoff_hash, handoff_expires_at, gate_hash,
                created_at, expires_at, revoked_at, role_revoked_at
            )
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, NULL, NULL)
            """,
            (gate_id, int(account_id), session_nonce, rauthy_sub, handoff_hash, handoff_expires_at, current_ts, expires_at),
        )
        row = conn.execute("SELECT * FROM rauthy_admin_gates WHERE id = ?", (gate_id,)).fetchone()
    assert row is not None
    return _gate_record_from_row(row), raw_handoff


def redeem_rauthy_admin_gate_handoff(
    conn: sqlite3.Connection,
    *,
    raw_handoff_token: str,
    now: float | None = None,
) -> tuple[RauthyAdminGateRecord, str] | None:
    """Atomically redeem a one-time handoff token and issue `(record, raw_gate_token)`."""
    if not raw_handoff_token or len(raw_handoff_token) > 256:
        return None
    current_ts = time.time() if now is None else now
    handoff_hash = _hash_gate_token(raw_handoff_token)
    raw_gate = secrets.token_urlsafe(32)
    gate_hash = _hash_gate_token(raw_gate)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM rauthy_admin_gates
            WHERE handoff_hash = ?
              AND handoff_expires_at >= ?
              AND revoked_at IS NULL
              AND expires_at > ?
            """,
            (handoff_hash, current_ts, current_ts),
        ).fetchone()
        if row is None:
            return None
        cur = conn.execute(
            """
            UPDATE rauthy_admin_gates
            SET handoff_hash = NULL, handoff_expires_at = NULL, gate_hash = ?
            WHERE id = ? AND handoff_hash = ?
            """,
            (gate_hash, str(row["id"]), handoff_hash),
        )
        if cur.rowcount != 1:
            return None
        updated = conn.execute("SELECT * FROM rauthy_admin_gates WHERE id = ?", (str(row["id"]),)).fetchone()
    if updated is None:
        return None
    return _gate_record_from_row(updated), raw_gate


def reissue_rauthy_admin_gate_handoff(
    conn: sqlite3.Connection,
    *,
    gate_id: str,
    account_id: int,
    session_nonce: str,
    ttl_seconds: float = RAUTHY_ADMIN_GATE_HANDOFF_TTL_SECONDS,
    now: float | None = None,
) -> str | None:
    """Give a new one-time handoff token to an active gate that has no gate cookie yet, and return it. None when the gate is not active, belongs to a different account or session, or was already entered."""
    current_ts = time.time() if now is None else now
    raw_handoff = secrets.token_urlsafe(32)
    with conn:
        cur = conn.execute(
            """
            UPDATE rauthy_admin_gates
            SET handoff_hash = ?, handoff_expires_at = MIN(expires_at, ?)
            WHERE id = ? AND account_id = ? AND session_nonce = ?
              AND revoked_at IS NULL AND expires_at > ? AND gate_hash IS NULL
            """,
            (_hash_gate_token(raw_handoff), current_ts + float(ttl_seconds), gate_id, int(account_id), session_nonce, current_ts),
        )
    return raw_handoff if cur.rowcount == 1 else None


def validate_rauthy_admin_gate(
    conn: sqlite3.Connection,
    *,
    raw_gate_token: str,
    now: float | None = None,
) -> RauthyAdminGateRecord | None:
    """Return the active gate record for `raw_gate_token`, or None when missing, expired, or revoked."""
    if not raw_gate_token or len(raw_gate_token) > 256:
        return None
    current_ts = time.time() if now is None else now
    gate_hash = _hash_gate_token(raw_gate_token)
    row = conn.execute(
        """
        SELECT * FROM rauthy_admin_gates
        WHERE gate_hash = ? AND revoked_at IS NULL AND expires_at > ?
        """,
        (gate_hash, current_ts),
    ).fetchone()
    return _gate_record_from_row(row) if row is not None else None


def list_active_rauthy_admin_gates(
    conn: sqlite3.Connection,
    *,
    account_id: int | None = None,
    now: float | None = None,
) -> list[RauthyAdminGateRecord]:
    """Return active (non-revoked, unexpired) Rauthy admin gates."""
    current_ts = time.time() if now is None else now
    if account_id is None:
        rows = conn.execute(
            "SELECT * FROM rauthy_admin_gates WHERE revoked_at IS NULL AND expires_at > ? ORDER BY expires_at DESC",
            (current_ts,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM rauthy_admin_gates WHERE account_id = ? AND revoked_at IS NULL AND expires_at > ? ORDER BY expires_at DESC",
            (int(account_id), current_ts),
        ).fetchall()
    return [_gate_record_from_row(r) for r in rows]


def has_active_rauthy_admin_gate_for_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    now: float | None = None,
) -> bool:
    """Return True when `account_id` still has at least one active Rauthy admin gate."""
    current_ts = time.time() if now is None else now
    row = conn.execute(
        "SELECT 1 FROM rauthy_admin_gates WHERE account_id = ? AND revoked_at IS NULL AND expires_at > ? LIMIT 1",
        (int(account_id), current_ts),
    ).fetchone()
    return row is not None


def revoke_rauthy_admin_gates(
    conn: sqlite3.Connection,
    *,
    account_id: int | None = None,
    session_nonce: str | None = None,
    now: float | None = None,
) -> list[RauthyAdminGateRecord]:
    """Revoke matching active Rauthy admin gates, clear token hashes, and return the revoked records."""
    if account_id is None and not session_nonce:
        raise ValueError("revoke_rauthy_admin_gates requires account_id or session_nonce")
    current_ts = time.time() if now is None else now
    clauses = ["revoked_at IS NULL"]
    params: list[Any] = []
    if account_id is not None:
        clauses.append("account_id = ?")
        params.append(int(account_id))
    if session_nonce is not None:
        clauses.append("session_nonce = ?")
        params.append(session_nonce)
    where_sql = " AND ".join(clauses)
    with conn:
        rows = conn.execute(f"SELECT * FROM rauthy_admin_gates WHERE {where_sql}", params).fetchall()
        if rows:
            conn.execute(
                f"UPDATE rauthy_admin_gates SET revoked_at = ?, handoff_hash = NULL, gate_hash = NULL WHERE {where_sql}",
                [current_ts, *params],
            )
    return [_gate_record_from_row(r) for r in rows]


def list_gates_pending_role_revocation(
    conn: sqlite3.Connection,
    *,
    now: float | None = None,
) -> list[RauthyAdminGateRecord]:
    """Return expired or revoked gates whose JIT Rauthy role has not yet been marked revoked."""
    current_ts = time.time() if now is None else now
    rows = conn.execute(
        """
        SELECT * FROM rauthy_admin_gates
        WHERE role_revoked_at IS NULL AND (revoked_at IS NOT NULL OR expires_at <= ?)
        ORDER BY created_at ASC
        """,
        (current_ts,),
    ).fetchall()
    return [_gate_record_from_row(r) for r in rows]


def mark_rauthy_admin_gate_role_revoked(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    now: float | None = None,
) -> int:
    """Mark all expired or revoked gates for `account_id` as role-revoked and return updated row count."""
    current_ts = time.time() if now is None else now
    with conn:
        cur = conn.execute(
            """
            UPDATE rauthy_admin_gates
            SET role_revoked_at = ?
            WHERE account_id = ? AND role_revoked_at IS NULL AND (revoked_at IS NOT NULL OR expires_at <= ?)
            """,
            (current_ts, int(account_id), current_ts),
        )
    return int(cur.rowcount)


# --- Rauthy Retirement & Recovery (BO1, BO5, BO8) -----------------------------------

_RECOVERY_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_RECOVERY_LOWER = "abcdefghijkmnopqrstuvwxyz"
_RECOVERY_DIGITS = "23456789"
_RECOVERY_SYMBOLS = "!@#$%^&*-_=+"
_RECOVERY_ALL = _RECOVERY_UPPER + _RECOVERY_LOWER + _RECOVERY_DIGITS + _RECOVERY_SYMBOLS


def generate_recovery_password(*, username: str | None = None, length: int = 24) -> str:
    """Generate a random ASCII password of the given length that passes `check_password_policy`."""
    if length < MIN_PASSWORD_LENGTH:
        raise ValueError(f"recovery password length must be >= {MIN_PASSWORD_LENGTH}")
    rng = secrets.SystemRandom()
    for _ in range(32):
        chars = [
            secrets.choice(_RECOVERY_UPPER),
            secrets.choice(_RECOVERY_LOWER),
            secrets.choice(_RECOVERY_DIGITS),
            secrets.choice(_RECOVERY_SYMBOLS),
        ]
        chars.extend(secrets.choice(_RECOVERY_ALL) for _ in range(length - len(chars)))
        rng.shuffle(chars)
        candidate = "".join(chars)
        try:
            check_password_policy(candidate, username=username)
        except PasswordRejected:
            continue
        return candidate
    raise RuntimeError("Failed to generate a policy-compliant recovery password")


def _auth_table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return row is not None


def _retire_idp_providers_file(data_dir: Path) -> bool:
    path = data_dir / "auth" / "idp_providers.json"
    if not path.is_file():
        return False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    items = raw.get("providers") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return False
    had_rauthy = any(isinstance(item, dict) and str(item.get("id") or "").strip() == "rauthy" for item in items)
    had_github = any(isinstance(item, dict) and item.get("type") == "github" for item in items)
    if had_rauthy or had_github:
        remaining = [entry for entry in load_idp_providers(data_dir) if entry.id != "rauthy"]
        save_idp_providers(data_dir, remaining)
    return had_rauthy


def retire_rauthy_auth_state(
    data_dir: Path | str,
    auth_conn: sqlite3.Connection,
    claire_conn: sqlite3.Connection,
) -> dict[str, Any]:
    """Idempotently retire Rauthy and GitHub IdP state and ensure every active account keeps a valid login credential."""
    root = Path(data_dir)
    now = time.time()
    rauthy_removed = _retire_idp_providers_file(root)

    deleted_identities = 0
    deleted_secrets = 0
    deleted_sessions = 0
    deleted_grants = 0
    revoked_gates = 0

    with auth_conn:
        if _auth_table_exists(auth_conn, "account_identities"):
            deleted_identities = int(auth_conn.execute("DELETE FROM account_identities WHERE provider_id = 'rauthy'").rowcount)
        if _auth_table_exists(auth_conn, "idp_client_secrets"):
            deleted_secrets = int(auth_conn.execute("DELETE FROM idp_client_secrets WHERE provider_id = 'rauthy'").rowcount)
        if _auth_table_exists(auth_conn, "idp_sessions"):
            deleted_sessions = int(auth_conn.execute("DELETE FROM idp_sessions WHERE provider_id = 'rauthy'").rowcount)
        if _auth_table_exists(auth_conn, "idp_account_grants"):
            deleted_grants = int(auth_conn.execute("DELETE FROM idp_account_grants WHERE provider_id = 'rauthy'").rowcount)
        if _auth_table_exists(auth_conn, "rauthy_admin_gates"):
            revoked_gates = int(
                auth_conn.execute(
                    "UPDATE rauthy_admin_gates SET revoked_at = COALESCE(revoked_at, ?), role_revoked_at = COALESCE(role_revoked_at, ?), handoff_hash = NULL, gate_hash = NULL WHERE revoked_at IS NULL OR role_revoked_at IS NULL",
                    (now, now),
                ).rowcount
            )
        if _auth_table_exists(auth_conn, "account_emails"):
            auth_conn.execute("UPDATE account_emails SET rauthy_synced = 0 WHERE rauthy_synced != 0")

    admin_row = claire_conn.execute("SELECT id FROM accounts WHERE role = 'admin' AND status = 'active' ORDER BY id ASC LIMIT 1").fetchone()
    actor_id = int(admin_row[0]) if admin_row is not None else 1

    active_rows = claire_conn.execute("SELECT id, username FROM accounts WHERE status = 'active' ORDER BY id ASC").fetchall()
    recovery_passwords: list[dict[str, Any]] = []
    for row in active_rows:
        aid = int(row[0])
        uname = str(row[1] or "")
        if has_password(auth_conn, aid):
            continue
        if list_account_identities(auth_conn, account_id=aid):
            continue
        password = generate_recovery_password(username=uname or None, length=24)
        set_password(auth_conn, aid, password, username=uname or None, now=now)
        record_admin_audit(
            auth_conn,
            actor_account_id=actor_id,
            action="migration.rauthy_retire.recovery_password",
            target_account_id=aid,
            detail={"reason": "no_local_password_or_external_idp"},
            now=now,
        )
        recovery_passwords.append({"account_id": aid, "username": uname, "password": password})

    return {
        "rauthy_removed": rauthy_removed,
        "deleted_identities": deleted_identities,
        "deleted_secrets": deleted_secrets,
        "deleted_sessions": deleted_sessions,
        "deleted_grants": deleted_grants,
        "revoked_gates": revoked_gates,
        "recovery_passwords": recovery_passwords,
    }
