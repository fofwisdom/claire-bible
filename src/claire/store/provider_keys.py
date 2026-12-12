"""계정 프로바이더 키 저장소 (설계 §11, §13.3 ``account_provider_keys``, P4 계약 스텁).

쓰기 전용 비밀이다(B6). 평문은 ``load_active_key``만 돌려주고, 그 밖의 함수와 API는 메타데이터만 다룬다.
AAD는 ``account_id|provider|key_id``이므로 암호문을 다른 행으로 옮기면 복호화가 실패한다.

레인 소유: L4-b.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from claire.core.secret_scrub import register_secret, scrub_text
from claire.store.secrets import clear_volatile_user_seals, generate_user_seal, register_volatile_user_seal

if TYPE_CHECKING:
    from claire.store.secrets import SecretService

KeyStatus = Literal["active", "rejected", "unverified"]
FINGERPRINT_PURPOSE = "provider_key_fingerprint"
KEY_STATUSES: Final[tuple[str, ...]] = ("active", "rejected", "unverified")
# 시험 호출에 쓰는 모델. ``Settings.gemini_model`` 기본값과 같다(멤버 키는 관리자 설정을 읽지 않는다).
VERIFY_MODELS: Final[dict[str, str]] = {"gemini": "gemini-3.1-flash-lite"}


# Key decryption audit (owner decision 2026-11-19): each decryption is recorded; rows are kept 31 days.
DECRYPTION_AUDIT_DAYS: Final[int] = 31
# request: the server prepared the provider context of the account for a request (a web or API request that uses the ingest service; a Telegram bot message). The service pool keeps the prepared context while the account, the settings, and the key rows are the same (``ingest.service._provider_context_state``), thus requests that follow each other give one record. verify: a check of the key. unseal: a sealed key (old rule) was stored again without the seal.
DECRYPTION_PURPOSES: Final[tuple[str, ...]] = ("request", "verify", "unseal")
# The process that decrypts: "api", "bot", or a worker loop. A long-running process sets it at start (cli._set_plugin_process).
_PROCESS_LABEL: list[str] = ["other"]


def set_process_label(name: str) -> None:
    _PROCESS_LABEL[0] = str(name or "other")


class ProviderKeyError(RuntimeError):
    """키 저장·검증 실패. 메시지에 키 원문을 넣지 않는다."""


class ProviderKeyVerifyUnavailable(ProviderKeyError):
    """시험 호출이 키 판정에 이르지 못했다(네트워크 오류·타임아웃·429·5xx 등). 메시지는 스크럽된 문구다.

    키를 거부로 기록하지 않고, 등록이면 저장하지 않는다.
    """


@dataclass(frozen=True, slots=True)
class ProviderKeyMeta:
    """§11.2 응답 필드 그대로. 키의 어떤 문자도 담지 않는다(D8)."""

    provider: str
    fingerprint: str  # 파생 HMAC 앞 8자리
    status: KeyStatus
    created_at: float
    last_verified_at: float | None
    last_used_at: float | None


@dataclass(frozen=True, slots=True)
class ActiveKey:
    """복호화한 키. 프로바이더 호출 직전에만 만든다."""

    provider: str
    fingerprint: str
    api_key: str

    def __repr__(self) -> str:  # 로그·예외에 원문이 찍히지 않게
        return f"ActiveKey(provider={self.provider!r}, fingerprint={self.fingerprint!r})"


def key_aad(account_id: int, provider: str, key_id: str) -> bytes:
    return f"{account_id}|{provider}|{key_id}".encode("utf-8")


def put_key(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    provider: str,
    api_key: str,
    status: KeyStatus,
    secret_service: "SecretService | None" = None,
    now: float | None = None,
    user_seal: str | bytes | None = None,
    model_prefs: dict[str, Any] | None = None,
    sealed: bool = False,
) -> ProviderKeyMeta:
    """Store or replace an account BYOK key.

    ``sealed=False`` (the rule, owner decision 2026-11-19): the server master key only, thus the Telegram bot process can decrypt the key.
    ``sealed=True``: the old split-key envelope (server master key and a browser seal). Only tests and the read of old rows use it.
    """
    if status not in KEY_STATUSES:
        raise ValueError("invalid key status")
    if not isinstance(api_key, str) or not api_key:
        raise ProviderKeyError("api key must be a non-empty string")
    register_secret(api_key)
    sec = _service(secret_service)
    ts = time.time() if now is None else now
    key_id = secrets.token_hex(16)
    if sealed:
        seal = user_seal if user_seal is not None else generate_user_seal()
        register_volatile_user_seal(account_id, seal)
        encrypted = sec.encrypt_with_user_seal(api_key, key_aad(account_id, provider, key_id), account_id=account_id, provider=provider, user_seal=seal)
    else:
        encrypted = sec.encrypt(api_key, key_aad(account_id, provider, key_id))
    fingerprint = sec.compute_fingerprint(api_key, purpose=FINGERPRINT_PURPOSE)[:8]
    verified_at = ts if status == "active" else None
    prefs_json = json.dumps(model_prefs if isinstance(model_prefs, dict) else {}, ensure_ascii=False)
    with conn:
        conn.execute(
            "DELETE FROM account_provider_keys WHERE account_id=? AND provider=?",
            (account_id, provider),
        )
        conn.execute(
            "INSERT INTO account_provider_keys (id, account_id, provider, ciphertext, nonce, key_version, "
            "fingerprint, status, created_at, last_verified_at, last_used_at, model_prefs_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
            (
                key_id, account_id, provider, encrypted.ciphertext, encrypted.nonce, encrypted.key_version,
                fingerprint, status, ts, verified_at, prefs_json,
            ),
        )
    return ProviderKeyMeta(
        provider=provider,
        fingerprint=fingerprint,
        status=status,
        created_at=ts,
        last_verified_at=verified_at,
        last_used_at=None,
    )


_META_COLUMNS = "provider, fingerprint, status, created_at, last_verified_at, last_used_at"


def _meta_from_row(row: sqlite3.Row | tuple) -> ProviderKeyMeta:
    provider, fingerprint, status, created_at, last_verified_at, last_used_at = tuple(row)
    return ProviderKeyMeta(
        provider=str(provider),
        fingerprint=str(fingerprint),
        status=status,
        created_at=float(created_at),
        last_verified_at=None if last_verified_at is None else float(last_verified_at),
        last_used_at=None if last_used_at is None else float(last_used_at),
    )


def get_key_meta(conn: sqlite3.Connection, *, account_id: int) -> list[ProviderKeyMeta]:
    rows = conn.execute(
        f"SELECT {_META_COLUMNS} FROM account_provider_keys WHERE account_id=? ORDER BY provider",
        (account_id,),
    ).fetchall()
    return [_meta_from_row(r) for r in rows]


def has_key(conn: sqlite3.Connection, *, account_id: int) -> bool:
    """관리자 목록용 등록 여부(§11.2)."""
    row = conn.execute("SELECT 1 FROM account_provider_keys WHERE account_id=? LIMIT 1", (account_id,)).fetchone()
    return row is not None


def key_rows_state(conn: sqlite3.Connection, *, account_id: int) -> tuple:
    """The stored form of the key rows of an account, without a decryption and without a record: a value that changes when a key is added, replaced, encrypted again, verified, rejected, or deleted, or when its model preferences change. A cache of the provider context compares it (``ingest.service._provider_context_state``)."""
    rows = conn.execute("SELECT id, provider, status, key_version, fingerprint, nonce, model_prefs_json FROM account_provider_keys WHERE account_id=? ORDER BY id", (int(account_id),)).fetchall()
    return tuple(tuple(row) for row in rows)


def delete_key(conn: sqlite3.Connection, *, account_id: int, provider: str | None = None) -> int:
    """Delete stored keys for an account and clear volatile seal if none remain."""
    with conn:
        if provider is None:
            cur = conn.execute("DELETE FROM account_provider_keys WHERE account_id=?", (account_id,))
        else:
            cur = conn.execute(
                "DELETE FROM account_provider_keys WHERE account_id=? AND provider=?", (account_id, provider)
            )
    if not has_key(conn, account_id=account_id):
        clear_volatile_user_seals(account_id)
    return int(cur.rowcount or 0)


def set_key_status(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    provider: str,
    status: KeyStatus,
    verified_at: float | None = None,
) -> None:
    if status not in KEY_STATUSES:
        raise ValueError("invalid key status")
    with conn:
        if verified_at is None:
            conn.execute(
                "UPDATE account_provider_keys SET status=? WHERE account_id=? AND provider=?",
                (status, account_id, provider),
            )
        else:
            conn.execute(
                "UPDATE account_provider_keys SET status=?, last_verified_at=? WHERE account_id=? AND provider=?",
                (status, verified_at, account_id, provider),
            )


def touch_last_used(conn: sqlite3.Connection, *, account_id: int, provider: str, now: float | None = None) -> None:
    ts = time.time() if now is None else now
    with conn:
        conn.execute(
            "UPDATE account_provider_keys SET last_used_at=? WHERE account_id=? AND provider=?",
            (ts, account_id, provider),
        )


def _service(secret_service: "SecretService | None") -> "SecretService":
    if secret_service is not None:
        return secret_service
    from claire.store.secrets import get_secret_service

    return get_secret_service()


def _decrypt_row(row: sqlite3.Row | tuple, *, account_id: int, sec: "SecretService", user_seal: str | bytes | None = None) -> ActiveKey:
    from claire.store.secrets import SecretDecryptionError

    key_id, provider, ciphertext, nonce, key_version, fingerprint = tuple(row)
    try:
        raw = sec.decrypt_with_user_seal(
            bytes(ciphertext),
            bytes(nonce),
            key_aad(account_id, str(provider), str(key_id)),
            account_id=account_id,
            provider=str(provider),
            key_version=int(key_version),
            user_seal=user_seal,
        )
    except SecretDecryptionError:
        raise ProviderKeyError("stored provider key could not be decrypted") from None
    try:
        api_key = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ProviderKeyError("stored provider key could not be decrypted") from None
    register_secret(api_key)
    return ActiveKey(provider=str(provider), fingerprint=str(fingerprint), api_key=api_key)


_KEY_COLUMNS = "id, provider, ciphertext, nonce, key_version, fingerprint"


def load_key(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    provider: str,
    purpose: str,
    secret_service: "SecretService | None" = None,
    user_seal: str | bytes | None = None,
) -> ActiveKey | None:
    """Decrypt a stored provider key regardless of status for reverification. The decryption is recorded (``purpose``)."""
    row = conn.execute(
        f"SELECT {_KEY_COLUMNS} FROM account_provider_keys WHERE account_id=? AND provider=?",
        (account_id, provider),
    ).fetchone()
    if row is None:
        return None
    return _decrypt_and_unseal(conn, row, account_id=account_id, sec=_service(secret_service), user_seal=user_seal, purpose=purpose)


def load_active_key(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    purpose: str,
    secret_service: "SecretService | None" = None,
    user_seal: str | bytes | None = None,
) -> ActiveKey | None:
    """Decrypt and return the active provider key for an account, or None. The decryption is recorded (``purpose``)."""
    rows = conn.execute(
        f"SELECT {_KEY_COLUMNS} FROM account_provider_keys WHERE account_id=? AND status='active' ORDER BY provider",
        (account_id,),
    ).fetchall()
    if not rows:
        return None
    from claire.accounts.provider_policy import MEMBER_KEY_PROVIDERS

    order = {name: i for i, name in enumerate(MEMBER_KEY_PROVIDERS)}
    row = min(rows, key=lambda r: order.get(str(tuple(r)[1]), len(order)))
    return _decrypt_and_unseal(conn, row, account_id=account_id, sec=_service(secret_service), user_seal=user_seal, purpose=purpose)


def _decrypt_and_unseal(conn: sqlite3.Connection, row: sqlite3.Row | tuple, *, account_id: int, sec: "SecretService", user_seal: str | bytes | None, purpose: str) -> ActiveKey:
    """Decrypt a row and record the decryption. A sealed row (old rule) that this process can decrypt is encrypted again with the server master key only.

    If the record cannot be written, the key is not returned (no decryption without a record).
    """
    from claire.store.secrets import SPLIT_KEY_VERSION_OFFSET

    key = _decrypt_row(row, account_id=account_id, sec=sec, user_seal=user_seal)
    key_id, provider, _ct, _nonce, key_version, fingerprint = tuple(row)
    record_decryption(conn, account_id=account_id, provider=str(provider), fingerprint=str(fingerprint), purpose=purpose)
    if int(key_version) >= SPLIT_KEY_VERSION_OFFSET:
        _store_unsealed(conn, key_id=str(key_id), account_id=account_id, provider=str(provider), api_key=key.api_key, sec=sec)
    return key


def record_decryption(conn: sqlite3.Connection, *, account_id: int, provider: str, fingerprint: str, purpose: str, now: float | None = None) -> None:
    """Add one decryption to the row of this minute, and delete the rows older than ``DECRYPTION_AUDIT_DAYS``."""
    if purpose not in DECRYPTION_PURPOSES:
        raise ValueError(f"unknown decryption purpose: {purpose!r}")
    ts = time.time() if now is None else now
    with conn:
        conn.execute(
            "INSERT INTO provider_key_decryptions (account_id, provider, fingerprint, process, purpose, minute, count, first_at, last_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?) "
            "ON CONFLICT(account_id, provider, fingerprint, process, purpose, minute) DO UPDATE SET count=count+1, last_at=excluded.last_at",
            (account_id, provider, fingerprint, _PROCESS_LABEL[0], purpose, int(ts // 60), ts, ts),
        )
        conn.execute("DELETE FROM provider_key_decryptions WHERE last_at < ?", (ts - DECRYPTION_AUDIT_DAYS * 86400,))


def prune_key_decryptions(conn: sqlite3.Connection, *, now: float | None = None) -> int:
    """Delete the decryption records older than ``DECRYPTION_AUDIT_DAYS``."""
    ts = time.time() if now is None else now
    with conn:
        cur = conn.execute("DELETE FROM provider_key_decryptions WHERE last_at < ?", (ts - DECRYPTION_AUDIT_DAYS * 86400,))
    return int(cur.rowcount)


@dataclass(frozen=True, slots=True)
class KeyDecryption:
    """One row of the decryption audit: decryptions of one key in one minute, by one process, for one purpose."""

    provider: str
    fingerprint: str
    process: str
    purpose: str
    count: int
    first_at: float
    last_at: float


def list_key_decryptions(conn: sqlite3.Connection, *, account_id: int, limit: int) -> list[KeyDecryption]:
    """The decryption records of the account, newest first."""
    rows = conn.execute(
        "SELECT provider, fingerprint, process, purpose, count, first_at, last_at FROM provider_key_decryptions "
        "WHERE account_id=? ORDER BY last_at DESC LIMIT ?",
        (account_id, int(limit)),
    ).fetchall()
    return [
        KeyDecryption(provider=str(r[0]), fingerprint=str(r[1]), process=str(r[2]), purpose=str(r[3]), count=int(r[4]), first_at=float(r[5]), last_at=float(r[6]))
        for r in rows
    ]


def _store_unsealed(conn: sqlite3.Connection, *, key_id: str, account_id: int, provider: str, api_key: str, sec: "SecretService") -> None:
    encrypted = sec.encrypt(api_key, key_aad(account_id, provider, key_id))
    with conn:
        conn.execute(
            "UPDATE account_provider_keys SET ciphertext=?, nonce=?, key_version=? WHERE id=? AND account_id=?",
            (encrypted.ciphertext, encrypted.nonce, encrypted.key_version, key_id, account_id),
        )


def unseal_keys(conn: sqlite3.Connection, *, account_id: int, secret_service: "SecretService | None" = None) -> int:
    """Encrypt the sealed keys (old rule) of an account again with the server master key only. Returns the number of changed keys.

    A sealed key needs the seal of the account (the volatile seal of this process). A key that this process cannot decrypt stays as it is.
    """
    from claire.store.secrets import SPLIT_KEY_VERSION_OFFSET

    sec = _service(secret_service)
    rows = conn.execute(
        f"SELECT {_KEY_COLUMNS} FROM account_provider_keys WHERE account_id=? AND key_version>=?",
        (account_id, SPLIT_KEY_VERSION_OFFSET),
    ).fetchall()
    changed = 0
    for row in rows:
        try:
            key = _decrypt_row(row, account_id=account_id, sec=sec)
        except ProviderKeyError:
            continue
        record_decryption(conn, account_id=account_id, provider=key.provider, fingerprint=key.fingerprint, purpose="unseal")
        _store_unsealed(conn, key_id=str(tuple(row)[0]), account_id=account_id, provider=key.provider, api_key=key.api_key, sec=sec)
        del key
        changed += 1
    return changed


def get_key_model_prefs(conn: sqlite3.Connection, *, account_id: int, provider: str = "gemini") -> dict[str, Any]:
    """Return stored per-account BYOK model preferences or an empty dictionary."""
    try:
        row = conn.execute(
            "SELECT model_prefs_json FROM account_provider_keys WHERE account_id=? AND provider=?",
            (account_id, provider),
        ).fetchone()
    except sqlite3.OperationalError:
        return {}
    if row is None or not row[0]:
        return {}
    try:
        parsed = json.loads(str(row[0]))
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    # A stored preference for the slot "embed" is ignored: the embedding model is fixed (EMD1).
    fm = parsed.get("feature_models")
    if isinstance(fm, dict) and "embed" in fm:
        parsed["feature_models"] = {slot: value for slot, value in fm.items() if slot != "embed"}
    return parsed


def set_key_model_prefs(conn: sqlite3.Connection, *, account_id: int, provider: str, model_prefs: dict[str, Any]) -> bool:
    """Replace the model preferences of a registered key; the key itself does not change. Return False when the account has no key of ``provider``."""
    prefs_json = json.dumps(model_prefs if isinstance(model_prefs, dict) else {}, ensure_ascii=False)
    with conn:
        cur = conn.execute(
            "UPDATE account_provider_keys SET model_prefs_json=? WHERE account_id=? AND provider=?",
            (prefs_json, account_id, provider),
        )
    return cur.rowcount > 0


_REJECT_CODES: Final[frozenset[int]] = frozenset({401, 403})
_REJECT_MARKERS: Final[tuple[str, ...]] = (
    "api key not valid",
    "api_key_invalid",
    "invalid api key",
    "api key expired",
    "permission_denied",
    "unauthenticated",
)


def _is_key_rejection(exc: BaseException) -> bool:
    """인증·권한 거부(401/403, API key invalid 계열)만 참. 나머지(네트워크·타임아웃·429·5xx·그 밖)는 거짓."""
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        if code in _REJECT_CODES:
            return True
        if code != 400:
            return False
    text = str(exc).lower()
    return any(marker in text for marker in _REJECT_MARKERS)


def verify_key(provider: str, api_key: str) -> tuple[bool, str]:
    """시험 호출. ``(ok, message)``. ``message``는 ``secret_scrub.scrub_text``를 거친 사용자용 문구다.

    gemini는 ``provider_manager``의 ``count_tokens`` 시험과 같은 방식을 쓴다. 테스트는 이 함수를 monkeypatch한다.
    ``(False, msg)``는 인증·권한 거부일 때만 돌려준다. 판정하지 못한 실패(네트워크 오류·타임아웃·429·5xx 등)는
    ``ProviderKeyVerifyUnavailable``을 낸다.
    """
    register_secret(api_key)
    if provider != "gemini":
        return False, "지원하지 않는 프로바이더입니다."
    model_name = VERIFY_MODELS[provider]
    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        client.models.count_tokens(model=model_name, contents="ping")
    except Exception as exc:  # noqa: BLE001  # 프로바이더 오류는 거부와 판정 불가로 나눈다
        detail = scrub_text(f"{type(exc).__name__}: {exc}", extra=(api_key,))
        if len(detail) > 300:
            detail = detail[:300] + "…"
        if _is_key_rejection(exc):
            return False, scrub_text(f"Gemini API 키 확인 실패: {detail}", extra=(api_key,))
        raise ProviderKeyVerifyUnavailable(
            scrub_text(f"Gemini API 키를 지금 확인할 수 없습니다: {detail}", extra=(api_key,))
        ) from None
    return True, f"Gemini API 키 확인 성공 (모델: {model_name})"
