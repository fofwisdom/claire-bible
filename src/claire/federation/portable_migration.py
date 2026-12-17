"""FEP-ef61 portable identity export, import, gateway/alias management, and Move migration."""

from __future__ import annotations

import asyncio
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
import json
import mimetypes
import os
import secrets
import sqlite3
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from ..core import ids
from ..store import accounts as accounts_store
from ..store import actor_keys
from ..store import federation as federation_store
from ..store import federation_media
from ..store import federation_media_uploads as uploads_store
from ..store import federation_notes as notes_store
from ..store import federation_profile_media as profile_media_store
from ..store.media import LocalMediaStore, MediaStoreError, is_object_storage_key
from ..store.secrets import SecretService
from . import portable
from .notes import clean_note_html

__all__ = [
    "BUNDLE_FORMAT",
    "MAX_BUNDLE_MEDIA_BLOB_BYTES",
    "MAX_BUNDLE_MEDIA_TOTAL_BYTES",
    "MAX_PASSPHRASE_LENGTH",
    "MIN_PASSPHRASE_LENGTH",
    "PBKDF2_ITERATIONS",
    "PortableMigrationError",
    "decrypt_portable_key",
    "encrypt_portable_key",
    "export_portable_bundle",
    "import_portable_bundle",
    "import_raw_portable_identity",
    "initiate_move",
    "parse_raw_private_key",
    "portable_state_view",
    "unlock_moved_account",
    "update_portable_settings",
]

BUNDLE_FORMAT = "claire-portable-v1"
PBKDF2_ITERATIONS = 600_000
MIN_PASSPHRASE_LENGTH = 12
MAX_PASSPHRASE_LENGTH = 512
MAX_BUNDLE_MEDIA_TOTAL_BYTES = 25 * 1024 * 1024
MAX_BUNDLE_MEDIA_BLOB_BYTES = 10 * 1024 * 1024
_MAX_GATEWAYS = 16
_MAX_ALIASES = 16
_MAX_ACTOR_PATH = 256
_MAX_IRI_LENGTH = 2048
_ED25519_PRIV_MULTICODEC = b"\x80\x26"
_MIME_EXTENSIONS: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/webm": ".weba",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
}


class PortableMigrationError(ValueError):
    """Raised when a portable identity export, import, update, or move fails."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise ValueError("empty base64url text")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _require_active_actor(conn: sqlite3.Connection, account_id: int) -> accounts_store.Account:
    try:
        account = accounts_store.AccountStore(conn).get(account_id)
    except accounts_store.AccountNotFound as exc:
        raise PortableMigrationError(400, "not_actor") from exc
    if account.status != "active" or not account.username:
        raise PortableMigrationError(400, "not_actor")
    return account


def _require_passphrase(raw: Any, *, error_code: str) -> str:
    if not isinstance(raw, str) or len(raw) < MIN_PASSPHRASE_LENGTH or len(raw) > MAX_PASSPHRASE_LENGTH:
        raise PortableMigrationError(400, error_code)
    return raw


def _validate_http_iri(raw: Any, *, origin: str, error_code: str) -> str:
    if not isinstance(raw, str):
        raise PortableMigrationError(400, error_code)
    text = raw.strip()
    if not text or len(text) > _MAX_IRI_LENGTH or any(ord(ch) <= 32 for ch in text):
        raise PortableMigrationError(400, error_code)
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise PortableMigrationError(400, error_code) from exc
    allow_http = origin.lower().startswith("http://")
    if parts.scheme not in (("https", "http") if allow_http else ("https",)):
        raise PortableMigrationError(400, error_code)
    if parts.username is not None or parts.password is not None or not parts.netloc:
        raise PortableMigrationError(400, error_code)
    if federation_store.iri_host(text) is None:
        raise PortableMigrationError(400, error_code)
    return text


def _normalize_gateway_origin(raw: Any, *, conn: sqlite3.Connection, origin: str) -> str:
    text = _validate_http_iri(raw, origin=origin, error_code="invalid_gateway")
    parts = urlsplit(text)
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise PortableMigrationError(400, "invalid_gateway")
    norm = f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    host = federation_store.iri_host(norm)
    if host is None:
        raise PortableMigrationError(400, "invalid_gateway")
    if norm != origin.rstrip("/").lower() and federation_store.blocking_domain(conn, host) is not None:
        raise PortableMigrationError(400, "blocked_domain")
    return norm


def _validate_alias_iri(raw: Any, *, conn: sqlite3.Connection, account: accounts_store.Account, origin: str) -> str:
    if not isinstance(raw, str):
        raise PortableMigrationError(400, "invalid_alias")
    text = raw.strip()
    if not text or len(text) > _MAX_IRI_LENGTH or any(ord(ch) <= 32 for ch in text):
        raise PortableMigrationError(400, "invalid_alias")
    parsed_portable = portable.parse_portable_uri(text)
    if parsed_portable is not None:
        if parsed_portable.gateway_origin is not None:
            _validate_http_iri(text, origin=origin, error_code="invalid_alias")
            host = federation_store.iri_host(text)
            if host is not None and federation_store.blocking_domain(conn, host) is not None:
                raise PortableMigrationError(400, "blocked_domain")
    else:
        _validate_http_iri(text, origin=origin, error_code="invalid_alias")
        host = federation_store.iri_host(text)
        if host is not None and federation_store.blocking_domain(conn, host) is not None:
            raise PortableMigrationError(400, "blocked_domain")
    own_aliases = portable.actor_iri_aliases(
        origin,
        account.public_id,
        portable_did=account.portable_did,
        portable_actor_path=account.portable_actor_path,
        gateways=account.portable_gateways,
    )
    if text in own_aliases:
        raise PortableMigrationError(400, "invalid_alias")
    return text


def _validate_actor_path(raw: Any) -> str:
    if not isinstance(raw, str):
        raise PortableMigrationError(400, "invalid_actor_path")
    text = raw.strip()
    if not text or not text.startswith("/") or len(text) > _MAX_ACTOR_PATH:
        raise PortableMigrationError(400, "invalid_actor_path")
    if any(ord(ch) <= 32 for ch in text) or any(ch in "?#\\" for ch in text) or ".." in text.split("/"):
        raise PortableMigrationError(400, "invalid_actor_path")
    if text != "/":
        text = text.rstrip("/")
    return text


def _normalize_gateways_list(raw_gateways: Any, *, conn: sqlite3.Connection, origin: str) -> list[str]:
    if not isinstance(raw_gateways, list) or len(raw_gateways) > _MAX_GATEWAYS:
        raise PortableMigrationError(400, "invalid_gateway")
    norm_origin = origin.rstrip("/")
    cleaned = [_normalize_gateway_origin(item, conn=conn, origin=origin) for item in raw_gateways]
    out: list[str] = [norm_origin] if norm_origin else []
    for item in cleaned:
        if item not in out:
            out.append(item)
    return out


def _normalize_aliases_list(raw_aliases: Any, *, conn: sqlite3.Connection, account: accounts_store.Account, origin: str) -> list[str]:
    if not isinstance(raw_aliases, list) or len(raw_aliases) > _MAX_ALIASES:
        raise PortableMigrationError(400, "invalid_alias")
    return list(dict.fromkeys(_validate_alias_iri(item, conn=conn, account=account, origin=origin) for item in raw_aliases))


def portable_state_view(account: accounts_store.Account, *, origin: str) -> dict[str, Any]:
    """Return the public API payload for an account's portable identity."""
    norm_origin = origin.rstrip("/")
    actor_path = account.portable_actor_path or portable.default_portable_actor_path(account.public_id)
    gateways = [gw.rstrip("/") for gw in account.portable_gateways if isinstance(gw, str) and gw.strip()]
    if account.portable_did and norm_origin and norm_origin not in gateways:
        gateways = [norm_origin, *gateways]
    return {
        "portable_did": account.portable_did,
        "compatible_id": portable.account_portable_actor_iri(account, origin) if account.portable_did else None,
        "actor_path": actor_path,
        "gateways": gateways,
        "aliases": list(account.aliases),
        "moved_to": account.moved_to_iri,
        "moved_locked": bool(getattr(account, "moved_locked", False)),
    }


def _media_store(data_dir: Path | str, secret_service: SecretService | None = None) -> LocalMediaStore:
    return LocalMediaStore(Path(data_dir) / "media", secret_service=secret_service)


def _run_async(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _extension_for_mime(media_type: str) -> str:
    clean = media_type.split(";", 1)[0].strip().lower()
    if clean in _MIME_EXTENSIONS:
        return _MIME_EXTENSIONS[clean]
    guessed = mimetypes.guess_extension(clean) or ""
    if guessed.startswith(".") and 2 <= len(guessed) <= 8 and guessed[1:].isalnum():
        return guessed.lower()
    return ""


def _derive_aes_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_portable_key(private_jwk: dict[str, str], *, portable_did: str, passphrase: str) -> dict[str, Any]:
    """Encrypt an Ed25519 private JWK with PBKDF2-HMAC-SHA256 and AES-256-GCM."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_aes_key(passphrase, salt, PBKDF2_ITERATIONS)
    aad = f"{BUNDLE_FORMAT}|{portable_did}".encode("utf-8")
    plaintext = json.dumps(private_jwk, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return {
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": _b64u_encode(salt),
        "cipher": "aes-256-gcm",
        "nonce": _b64u_encode(nonce),
        "ciphertext": _b64u_encode(ciphertext),
    }


def decrypt_portable_key(encrypted: dict[str, Any], *, portable_did: str, passphrase: str) -> dict[str, str]:
    """Decrypt a passphrase-protected Ed25519 private JWK from an export bundle."""
    if not isinstance(encrypted, dict):
        raise PortableMigrationError(400, "invalid_bundle")
    if encrypted.get("kdf") != "pbkdf2-hmac-sha256" or encrypted.get("cipher") != "aes-256-gcm":
        raise PortableMigrationError(400, "invalid_bundle")
    iterations = encrypted.get("iterations")
    if isinstance(iterations, bool) or not isinstance(iterations, int) or iterations < 100_000 or iterations > 2_000_000:
        raise PortableMigrationError(400, "invalid_bundle")
    try:
        salt = _b64u_decode(str(encrypted.get("salt") or ""))
        nonce = _b64u_decode(str(encrypted.get("nonce") or ""))
        ciphertext = _b64u_decode(str(encrypted.get("ciphertext") or ""))
    except ValueError as exc:
        raise PortableMigrationError(400, "invalid_bundle") from exc
    if len(salt) != 16 or len(nonce) != 12 or len(ciphertext) < 16:
        raise PortableMigrationError(400, "invalid_bundle")
    key = _derive_aes_key(passphrase, salt, iterations)
    aad = f"{BUNDLE_FORMAT}|{portable_did}".encode("utf-8")
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise PortableMigrationError(400, "invalid_passphrase") from exc
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PortableMigrationError(400, "invalid_bundle") from exc
    if not isinstance(parsed, dict):
        raise PortableMigrationError(400, "invalid_bundle")
    return {str(k): str(v) for k, v in parsed.items()}


def parse_raw_private_key(raw_key: Any, *, expected_did: str) -> dict[str, str]:
    """Validate an imported JWK or multibase Ed25519 private key against its DID."""
    if not isinstance(expected_did, str) or not expected_did.startswith("did:key:z"):
        raise PortableMigrationError(400, "invalid_did")
    priv_jwk: dict[str, str]
    if isinstance(raw_key, dict):
        if raw_key.get("kty") != "OKP" or raw_key.get("crv") != "Ed25519" or not isinstance(raw_key.get("d"), str):
            raise PortableMigrationError(400, "invalid_private_key")
        try:
            priv_bytes = _b64u_decode(raw_key["d"])
        except ValueError as exc:
            raise PortableMigrationError(400, "invalid_private_key") from exc
        if len(priv_bytes) != 32:
            raise PortableMigrationError(400, "invalid_private_key")
        priv_obj = ed25519.Ed25519PrivateKey.from_private_bytes(priv_bytes)
        expected_x = _b64u_encode(priv_obj.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        if raw_key.get("x") is not None and raw_key.get("x") != expected_x:
            raise PortableMigrationError(400, "invalid_private_key")
        priv_jwk = {"kty": "OKP", "crv": "Ed25519", "alg": "Ed25519", "x": expected_x, "d": _b64u_encode(priv_bytes)}
    elif isinstance(raw_key, str) and len(raw_key.strip()) >= 2:
        text = raw_key.strip()
        try:
            if text.startswith("z"):
                decoded = actor_keys.decode_base58btc(text[1:])
            elif text.startswith("u"):
                decoded = _b64u_decode(text[1:])
            else:
                raise PortableMigrationError(400, "invalid_private_key")
        except ValueError as exc:
            raise PortableMigrationError(400, "invalid_private_key") from exc
        if decoded.startswith(_ED25519_PRIV_MULTICODEC) and len(decoded) in (34, 66):
            seed = decoded[2:34]
        elif len(decoded) == 32:
            seed = decoded
        else:
            raise PortableMigrationError(400, "invalid_private_key")
        priv_obj = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
        expected_x = _b64u_encode(priv_obj.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        priv_jwk = {"kty": "OKP", "crv": "Ed25519", "alg": "Ed25519", "x": expected_x, "d": _b64u_encode(seed)}
    else:
        raise PortableMigrationError(400, "invalid_private_key")
    if actor_keys.portable_did_from_public_jwk(priv_jwk) != expected_did:
        raise PortableMigrationError(400, "invalid_private_key")
    return priv_jwk


def update_portable_settings(conn: sqlite3.Connection, *, account_id: int, origin: str, data_dir: Path | None, gateways: Any = None, aliases: Any = None, now: float) -> accounts_store.Account:
    """Update secondary gateways and aliases on an active portable actor and queue update_actor."""
    account = _require_active_actor(conn, account_id)
    account = portable.ensure_account_portable_identity(conn, account, data_dir=data_dir, origin=origin, now=now)
    next_gateways = _normalize_gateways_list(gateways, conn=conn, origin=origin) if gateways is not None else list(account.portable_gateways)
    next_aliases = _normalize_aliases_list(aliases, conn=conn, account=account, origin=origin) if aliases is not None else list(account.aliases)
    updated = accounts_store.AccountStore(conn).set_portable_identity(account_id, gateways=next_gateways, aliases=next_aliases, touch_updated_at=True, now=now)
    federation_store.add_outbox_task(conn, account_id=account_id, kind="update_actor", object_public_id=None, now=now)
    conn.commit()
    return updated


def export_portable_bundle(
    conn: sqlite3.Connection,
    auth_conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account_id: int,
    origin: str,
    data_dir: Path | None = None,
    secret_service: SecretService,
    passphrase: Any,
    include_media: bool = True,
    now: float,
) -> dict[str, Any]:
    """Export an encrypted portable identity bundle containing keys, profile, graph, notes, and optional media binaries."""
    account = _require_active_actor(conn, account_id)
    secret = _require_passphrase(passphrase, error_code="weak_passphrase")
    account = portable.ensure_account_portable_identity(conn, account, data_dir=data_dir, origin=origin, now=now)
    assert account.portable_did is not None
    pairs = actor_keys.load_actor_keys(auth_conn, account.id, secret_service)
    portable_pair = next((pair for pair in pairs if pair.alg == actor_keys.PORTABLE_KEY_ALG), None)
    if portable_pair is None:
        raise PortableMigrationError(400, "not_actor")
    followers = [
        {"actor_iri": row.actor_iri, "inbox_iri": row.inbox_iri, "shared_inbox_iri": row.shared_inbox_iri}
        for row in federation_store.list_followers(conn, account.id, limit=5000)
    ]

    media_blobs: dict[str, dict[str, Any]] = {}
    media_total_bytes = 0
    media_omitted_count = 0
    omitted_keys: set[str] = set()
    media_store = _media_store(data_dir, secret_service) if (include_media and data_dir is not None) else None

    def _collect_blob(
        store_key: str | None,
        *,
        kind: str,
        media_type: str | None,
        width: int | None,
        height: int | None,
        blurhash: str | None,
    ) -> str | None:
        nonlocal media_total_bytes, media_omitted_count
        if media_store is None or not store_key or not is_object_storage_key(store_key):
            return None
        try:
            obj = _run_async(media_store.get(store_key))
        except (MediaStoreError, ValueError):
            obj = None
        if obj is None:
            if store_key not in omitted_keys:
                omitted_keys.add(store_key)
                media_omitted_count += 1
            return None
        raw = obj.body
        resolved_mime = (media_type or obj.content_type or "").split(";", 1)[0].strip().lower()
        inferred_kind = federation_media.media_kind(resolved_mime)
        if inferred_kind is None:
            if store_key not in omitted_keys:
                omitted_keys.add(store_key)
                media_omitted_count += 1
            return None
        digest = portable.sha256_multibase(raw)
        if digest in media_blobs:
            return digest
        if len(raw) > MAX_BUNDLE_MEDIA_BLOB_BYTES or media_total_bytes + len(raw) > MAX_BUNDLE_MEDIA_TOTAL_BYTES:
            if store_key not in omitted_keys:
                omitted_keys.add(store_key)
                media_omitted_count += 1
            return None
        media_total_bytes += len(raw)
        media_blobs[digest] = {
            "media_type": resolved_mime,
            "kind": kind if kind in ("image", "video", "audio") else inferred_kind,
            "width": width,
            "height": height,
            "blurhash": blurhash,
            "data_b64": base64.b64encode(raw).decode("ascii"),
        }
        return digest

    avatar_digest: str | None = None
    header_digest: str | None = None
    if media_store is not None:
        profile_media = profile_media_store.list_account_profile_media(conn, account.id)
        av_pm = profile_media.get("avatar")
        if av_pm is not None:
            avatar_digest = _collect_blob(av_pm.store_key, kind="image", media_type=av_pm.media_type, width=av_pm.width, height=av_pm.height, blurhash=av_pm.blurhash)
        elif account.avatar_media_key:
            avatar_digest = _collect_blob(account.avatar_media_key, kind="image", media_type=None, width=None, height=None, blurhash=None)
        hd_pm = profile_media.get("header")
        if hd_pm is not None:
            header_digest = _collect_blob(hd_pm.store_key, kind="image", media_type=hd_pm.media_type, width=hd_pm.width, height=hd_pm.height, blurhash=hd_pm.blurhash)
        elif account.header_media_key:
            header_digest = _collect_blob(account.header_media_key, kind="image", media_type=None, width=None, height=None, blurhash=None)

    following: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    if client_conn is not None:
        for row in client_conn.execute(
            "SELECT request, actor_iri, actor_type, inbox_iri, shared_inbox_iri, display_name, state FROM federation_following WHERE account_id=? ORDER BY id",
            (account.id,),
        ).fetchall():
            following.append(
                {
                    "request": str(row[0]),
                    "actor_iri": row[1],
                    "actor_type": row[2],
                    "inbox_iri": row[3],
                    "shared_inbox_iri": row[4],
                    "display_name": row[5],
                    "state": str(row[6]),
                }
            )
        for row in notes_store.list_notes(client_conn, account.id, limit=5000):
            attachments_out = [dict(att) for att in row.attachments if isinstance(att, dict)]
            if media_store is not None and attachments_out:
                upload_rows = client_conn.execute(
                    f"SELECT {uploads_store._COLUMNS} FROM federation_media_uploads WHERE account_id=? AND note_public_id=? AND status='ready'",
                    (account.id, row.public_id),
                ).fetchall()
                uploads = [uploads_store._row_to_upload(ur) for ur in upload_rows]
                by_pid = {u.public_id: u for u in uploads}
                by_digest = {u.digest_multibase: u for u in uploads if u.digest_multibase}
                for att in attachments_out:
                    att_id = att.get("id")
                    att_dig = att.get("digest_multibase")
                    upload = by_pid.get(str(att_id)) if att_id else None
                    if upload is None and att_dig:
                        upload = by_digest.get(str(att_dig))
                    if upload is None:
                        continue
                    blob_digest = _collect_blob(
                        upload.store_key,
                        kind=upload.kind,
                        media_type=upload.media_type,
                        width=upload.width,
                        height=upload.height,
                        blurhash=upload.blurhash,
                    )
                    if blob_digest and not att.get("digest_multibase"):
                        att["digest_multibase"] = blob_digest
                    if upload.poster_key:
                        poster_digest = _collect_blob(
                            upload.poster_key,
                            kind="image",
                            media_type=None,
                            width=None,
                            height=None,
                            blurhash=upload.blurhash,
                        )
                        if poster_digest and not att.get("poster_digest_multibase"):
                            att["poster_digest_multibase"] = poster_digest
            notes.append(
                {
                    "public_id": str(row.public_id),
                    "portable_path": row.portable_path or portable.default_portable_object_path(row.public_id),
                    "in_reply_to_iri": row.in_reply_to_iri,
                    "audience_iri": row.audience_iri,
                    "content_text": row.content_text,
                    "content_html": row.content_html,
                    "mentions": row.mentions,
                    "summary": row.summary,
                    "sensitive": row.sensitive,
                    "language": row.language,
                    "tags": row.tags,
                    "attachments": attachments_out,
                    "poll": row.poll,
                    "quote_of_iri": row.quote_of_iri,
                    "quote_author_iri": row.quote_author_iri,
                    "quote_policy": row.quote_policy,
                    "visibility": row.visibility,
                    "target_kb_iri": row.target_kb_iri,
                    "direct_recipients": list(row.direct_recipients),
                    "published_at": row.published_at,
                    "updated_at": row.updated_at,
                    "edited_at": row.edited_at,
                }
            )
    state = portable_state_view(account, origin=origin)
    return {
        "format": BUNDLE_FORMAT,
        "exported_at": now,
        "portable_did": account.portable_did,
        "actor_path": state["actor_path"],
        "gateways": state["gateways"],
        "aliases": state["aliases"],
        "moved_to": account.moved_to_iri,
        "encrypted_key": encrypt_portable_key(portable_pair.private_jwk, portable_did=account.portable_did, passphrase=secret),
        "profile": {
            "display_name": account.display_name,
            "summary": account.summary,
            "profile_public": bool(account.profile_public),
            "indexable": bool(account.indexable),
            "fields": [dict(f) for f in account.profile_fields],
            "avatar_digest": avatar_digest,
            "header_digest": header_digest,
        },
        "media_blobs": media_blobs,
        "media_omitted_count": media_omitted_count,
        "media_total_bytes": media_total_bytes,
        "followers": followers,
        "following": following,
        "notes": notes,
    }


def _check_duplicate_did(conn: sqlite3.Connection, portable_did: str, account_id: int) -> None:
    existing = accounts_store.AccountStore(conn).find_by_portable_did(portable_did)
    if existing is not None and existing.id != account_id:
        raise PortableMigrationError(409, "did_already_registered")


# The IRI fields of a note in a bundle. Each one is empty or an http(s) IRI; a page shows ``in_reply_to_iri`` as a link (security review 2026-12-14, XSS-3).
_NOTE_IRI_FIELDS = ("in_reply_to_iri", "audience_iri", "quote_of_iri", "quote_author_iri")
# The URL fields of an attachment of a note in a bundle (``_serialize_attached`` in ``api/accounts_routes/federation_notes.py``).
_ATTACHMENT_URL_FIELDS = ("url", "poster_url")


def _is_http_iri(value: Any) -> bool:
    if not isinstance(value, str) or value != value.strip() or not value:
        return False
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _check_note_item(item: dict[str, Any]) -> None:
    """Refuse a note of a bundle whose IRI fields, attachment URLs, or mention IRIs are not http(s): 400 ``invalid_bundle``, the same answer as each other malformed note."""
    for name in _NOTE_IRI_FIELDS:
        value = item.get(name)
        if value is not None and not _is_http_iri(value):
            raise PortableMigrationError(400, "invalid_bundle")
    attachments = item.get("attachments") or []
    if not isinstance(attachments, list):
        raise PortableMigrationError(400, "invalid_bundle")
    for attachment in attachments:
        if not isinstance(attachment, dict):
            raise PortableMigrationError(400, "invalid_bundle")
        for name in _ATTACHMENT_URL_FIELDS:
            value = attachment.get(name)
            if value is not None and not _is_http_iri(value):
                raise PortableMigrationError(400, "invalid_bundle")
    mentions = item.get("mentions")
    if mentions is not None:
        if not isinstance(mentions, list):
            raise PortableMigrationError(400, "invalid_bundle")
        for mention in mentions:
            if not isinstance(mention, dict):
                raise PortableMigrationError(400, "invalid_bundle")
            iri = mention.get("iri")
            if iri is not None and not _is_http_iri(iri):
                raise PortableMigrationError(400, "invalid_bundle")
    vis = item.get("visibility")
    if vis is not None and (not isinstance(vis, str) or vis not in notes_store.NOTE_VISIBILITIES):
        raise PortableMigrationError(400, "invalid_bundle")
    kb_iri = item.get("target_kb_iri")
    if kb_iri is not None and not _is_http_iri(kb_iri):
        raise PortableMigrationError(400, "invalid_bundle")
    direct_recipients = item.get("direct_recipients")
    if direct_recipients is not None:
        if not isinstance(direct_recipients, list) or any(not _is_http_iri(r) for r in direct_recipients):
            raise PortableMigrationError(400, "invalid_bundle")


def _check_followers(raw_followers: Any) -> list[dict[str, Any]]:
    """Validate bundle ``followers`` entries before any DB writes."""
    if raw_followers is None:
        return []
    if not isinstance(raw_followers, list):
        raise PortableMigrationError(400, "invalid_bundle")
    for entry in raw_followers:
        if not isinstance(entry, dict) or not _is_http_iri(entry.get("actor_iri")) or not _is_http_iri(entry.get("inbox_iri")):
            raise PortableMigrationError(400, "invalid_bundle")
        shared = entry.get("shared_inbox_iri")
        if shared is not None and not _is_http_iri(shared):
            raise PortableMigrationError(400, "invalid_bundle")
    return raw_followers


def _check_following(raw_following: Any) -> list[dict[str, Any]]:
    """Validate bundle ``following`` entries before any DB writes."""
    if raw_following is None:
        return []
    if not isinstance(raw_following, list):
        raise PortableMigrationError(400, "invalid_bundle")
    for entry in raw_following:
        if not isinstance(entry, dict) or not isinstance(entry.get("request"), str):
            raise PortableMigrationError(400, "invalid_bundle")
        for field in ("actor_iri", "inbox_iri", "shared_inbox_iri"):
            value = entry.get(field)
            if value is not None and not _is_http_iri(value):
                raise PortableMigrationError(400, "invalid_bundle")
    return raw_following


def _check_media_blobs(raw_blobs: Any, raw_profile: Any) -> dict[str, dict[str, Any]]:
    """Validate ``media_blobs`` and profile digests before any writes."""
    if isinstance(raw_profile, dict):
        for field_name in ("avatar_digest", "header_digest"):
            dig = raw_profile.get(field_name)
            if dig is not None and not portable.is_valid_sha256_multibase(dig):
                raise PortableMigrationError(400, "invalid_media_digest")
    if raw_blobs is None:
        return {}
    if not isinstance(raw_blobs, dict):
        raise PortableMigrationError(400, "invalid_bundle")
    validated: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for digest, entry in raw_blobs.items():
        if not portable.is_valid_sha256_multibase(digest):
            raise PortableMigrationError(400, "invalid_media_digest")
        if not isinstance(entry, dict):
            raise PortableMigrationError(400, "invalid_bundle")
        media_type = str(entry.get("media_type") or "").split(";", 1)[0].strip().lower()
        kind = federation_media.media_kind(media_type)
        if kind is None:
            raise PortableMigrationError(400, "unsupported_media_type")
        data_b64 = entry.get("data_b64")
        if not isinstance(data_b64, str) or not data_b64:
            raise PortableMigrationError(400, "invalid_bundle")
        if len(data_b64) > (MAX_BUNDLE_MEDIA_BLOB_BYTES * 4 // 3 + 16):
            raise PortableMigrationError(400, "file_too_large")
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise PortableMigrationError(400, "invalid_bundle") from exc
        if len(raw) > MAX_BUNDLE_MEDIA_BLOB_BYTES:
            raise PortableMigrationError(400, "file_too_large")
        total_bytes += len(raw)
        if total_bytes > MAX_BUNDLE_MEDIA_TOTAL_BYTES:
            raise PortableMigrationError(400, "file_too_large")
        if portable.sha256_multibase(raw) != digest:
            raise PortableMigrationError(400, "invalid_media_digest")
        width = entry.get("width")
        if width is not None and (isinstance(width, bool) or not isinstance(width, int) or width < 0):
            raise PortableMigrationError(400, "invalid_bundle")
        height = entry.get("height")
        if height is not None and (isinstance(height, bool) or not isinstance(height, int) or height < 0):
            raise PortableMigrationError(400, "invalid_bundle")
        blurhash = entry.get("blurhash")
        if blurhash is not None and not isinstance(blurhash, str):
            raise PortableMigrationError(400, "invalid_bundle")
        validated[digest] = {
            "raw": raw,
            "media_type": media_type,
            "kind": kind,
            "width": width,
            "height": height,
            "blurhash": blurhash,
        }
    return validated


def _check_notes(notes: Any) -> None:
    """Check each note of a bundle (``_check_note_item``). ``import_portable_bundle`` calls it before its first write, so that a refused bundle changes nothing."""
    if not isinstance(notes, list):
        raise PortableMigrationError(400, "invalid_bundle")
    for item in notes:
        if not isinstance(item, dict) or not isinstance(item.get("content_text"), str) or not isinstance(item.get("content_html"), str):
            raise PortableMigrationError(400, "invalid_bundle")
        _check_note_item(item)


def _relink_note_attachments(
    client_conn: sqlite3.Connection,
    *,
    account_id: int,
    note_public_id: int,
    attachments: list[dict[str, Any]],
    origin: str,
    media_store: LocalMediaStore | None,
    validated_blobs: dict[str, dict[str, Any]],
    now: float,
) -> list[dict[str, Any]]:
    if media_store is None or not validated_blobs or not attachments:
        return attachments
    base_origin = origin.rstrip("/")
    out: list[dict[str, Any]] = []
    changed = False
    for att in attachments:
        att_copy = dict(att)
        att_digest = att_copy.get("digest_multibase")
        if isinstance(att_digest, str) and att_digest in validated_blobs:
            blob = validated_blobs[att_digest]
            upload_pid = f"fm_{secrets.token_urlsafe(12)}"
            ext = _extension_for_mime(blob["media_type"])
            store_key = f"federation/uploads/{account_id}/{upload_pid}{ext}"
            _run_async(media_store.put(store_key, blob["raw"], blob["media_type"]))

            poster_key: str | None = None
            resolved_poster_digest: str | None = None
            poster_digest = att_copy.get("poster_digest_multibase")
            if isinstance(poster_digest, str) and poster_digest in validated_blobs:
                pblob = validated_blobs[poster_digest]
                if pblob["kind"] == "image":
                    pext = _extension_for_mime(pblob["media_type"])
                    poster_key = f"federation/uploads/{account_id}/{upload_pid}.poster{pext}"
                    _run_async(media_store.put(poster_key, pblob["raw"], pblob["media_type"]))
                    resolved_poster_digest = poster_digest

            focal = att_copy.get("focal_point")
            fx = float(focal[0]) if isinstance(focal, (list, tuple)) and len(focal) == 2 and isinstance(focal[0], (int, float)) else None
            fy = float(focal[1]) if isinstance(focal, (list, tuple)) and len(focal) == 2 and isinstance(focal[1], (int, float)) else None
            raw_dur = att_copy.get("duration")
            duration = float(raw_dur) if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) else None
            blurhash = blob["blurhash"] if blob["blurhash"] is not None else (att_copy.get("blurhash") if isinstance(att_copy.get("blurhash"), str) else None)
            width = blob["width"] if blob["width"] is not None else (att_copy.get("width") if isinstance(att_copy.get("width"), int) else None)
            height = blob["height"] if blob["height"] is not None else (att_copy.get("height") if isinstance(att_copy.get("height"), int) else None)
            client_conn.execute(
                "INSERT INTO federation_media_uploads (public_id, account_id, kind, status, store_key, poster_key, media_type, byte_size, width, height, duration_seconds, blurhash, alt_text, focal_x, focal_y, note_public_id, error_code, created_at, updated_at, digest_multibase, poster_digest_multibase) VALUES (?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)",
                (
                    upload_pid,
                    account_id,
                    blob["kind"],
                    store_key,
                    poster_key,
                    blob["media_type"],
                    len(blob["raw"]),
                    width,
                    height,
                    duration,
                    blurhash,
                    str(att_copy.get("name") or ""),
                    fx,
                    fy,
                    note_public_id,
                    now,
                    now,
                    att_digest,
                    resolved_poster_digest,
                ),
            )
            att_copy["id"] = upload_pid
            if "media_id" in att_copy:
                att_copy["media_id"] = upload_pid
            att_copy["url"] = f"{base_origin}/media/federation/{upload_pid}"
            if poster_key:
                att_copy["poster_url"] = f"{base_origin}/media/federation/{upload_pid}/poster"
                att_copy["poster_digest_multibase"] = resolved_poster_digest
            att_copy["digest_multibase"] = att_digest
            if not att_copy.get("media_type"):
                att_copy["media_type"] = blob["media_type"]
            changed = True
        out.append(att_copy)
    if changed:
        client_conn.execute("UPDATE federation_notes SET attachments_json=? WHERE public_id=?", (json.dumps(out, ensure_ascii=False), note_public_id))
    return out


def _restore_notes(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection,
    *,
    account: accounts_store.Account,
    salt: bytes,
    notes: Any,
    origin: str,
    media_store: LocalMediaStore | None,
    validated_blobs: dict[str, dict[str, Any]],
    now: float,
) -> int:
    _check_notes(notes)

    def _taken(number: int) -> bool:
        return conn.execute("SELECT 1 FROM federation_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_rendition_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_tombstones WHERE public_id=?", (number, number, number)).fetchone() is not None

    imported = 0
    for item in notes:
        if not isinstance(item, dict) or not isinstance(item.get("content_text"), str) or not isinstance(item.get("content_html"), str):
            raise PortableMigrationError(400, "invalid_bundle")
        portable_path = item.get("portable_path")
        clean_path = _validate_actor_path(portable_path) if isinstance(portable_path, str) and portable_path.strip() else None
        if clean_path and client_conn.execute("SELECT 1 FROM federation_notes WHERE account_id=? AND portable_path=?", (account.id, clean_path)).fetchone() is not None:
            continue
        raw_pid = item.get("public_id")
        desired_pid = int(raw_pid) if isinstance(raw_pid, str) and raw_pid.isascii() and raw_pid.isdigit() and raw_pid[0] != "0" else None
        can_keep_pid = desired_pid is not None and not _taken(desired_pid) and client_conn.execute("SELECT 1 FROM federation_notes WHERE public_id=?", (desired_pid,)).fetchone() is None
        note_visibility = str(item.get("visibility") or "public")
        note_kb_iri = item.get("target_kb_iri")
        note_direct = list(item.get("direct_recipients") or [])
        note_attachments = list(item.get("attachments") or [])
        if can_keep_pid and desired_pid is not None:
            client_conn.execute(
                "INSERT INTO federation_notes (public_id, account_id, in_reply_to_iri, audience_iri, content_text, content_html, mentions_json, summary, sensitive, language, tags_json, edited_at, published_at, updated_at, quote_of_iri, quote_author_iri, quote_state, quote_policy, attachments_json, poll_json, portable_path, visibility, target_kb_iri, direct_recipients_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    desired_pid,
                    account.id,
                    item.get("in_reply_to_iri"),
                    item.get("audience_iri"),
                    item["content_text"],
                    clean_note_html(item["content_html"]),
                    json.dumps(item.get("mentions") or [], ensure_ascii=False),
                    item.get("summary"),
                    1 if item.get("sensitive") else 0,
                    item.get("language"),
                    json.dumps(item.get("tags") or [], ensure_ascii=False),
                    item.get("edited_at"),
                    float(item.get("published_at") or now),
                    float(item.get("updated_at") or now),
                    item.get("quote_of_iri"),
                    item.get("quote_author_iri"),
                    "pending" if item.get("quote_of_iri") else None,
                    str(item.get("quote_policy") or "public"),
                    json.dumps(note_attachments, ensure_ascii=False),
                    None if item.get("poll") is None else json.dumps(item.get("poll"), ensure_ascii=False, sort_keys=True),
                    clean_path or portable.default_portable_object_path(desired_pid),
                    note_visibility,
                    note_kb_iri,
                    json.dumps(note_direct, ensure_ascii=False),
                ),
            )
            created_pid = desired_pid
        else:
            created = notes_store.add_note(
                client_conn,
                account_id=account.id,
                salt=salt,
                taken=_taken,
                in_reply_to_iri=item.get("in_reply_to_iri"),
                audience_iri=item.get("audience_iri"),
                content_text=item["content_text"],
                content_html=clean_note_html(item["content_html"]),
                mentions=list(item.get("mentions") or []),
                summary=item.get("summary"),
                sensitive=bool(item.get("sensitive")),
                language=item.get("language"),
                tags=list(item.get("tags") or []),
                now=float(item.get("published_at") or now),
                quote_of_iri=item.get("quote_of_iri"),
                quote_author_iri=item.get("quote_author_iri"),
                quote_policy=str(item.get("quote_policy") or "public"),
                attachments=note_attachments,
                poll=item.get("poll"),
                portable_path=clean_path,
                visibility=cast(notes_store.NoteVisibility, note_visibility),
                target_kb_iri=note_kb_iri,
                direct_recipients=note_direct,
            )
            created_pid = created.public_id
        _relink_note_attachments(
            client_conn,
            account_id=account.id,
            note_public_id=created_pid,
            attachments=note_attachments,
            origin=origin,
            media_store=media_store,
            validated_blobs=validated_blobs,
            now=now,
        )
        imported += 1
    return imported


def import_portable_bundle(
    conn: sqlite3.Connection,
    auth_conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account_id: int,
    origin: str,
    data_dir: Path | None = None,
    secret_service: SecretService,
    bundle: Any,
    passphrase: Any,
    now: float,
) -> tuple[accounts_store.Account, dict[str, int]]:
    """Verify, decrypt, and import an encrypted claire-portable-v1 bundle."""
    account = _require_active_actor(conn, account_id)
    if not isinstance(bundle, dict) or bundle.get("format") != BUNDLE_FORMAT:
        raise PortableMigrationError(400, "invalid_bundle")
    secret = _require_passphrase(passphrase, error_code="invalid_passphrase")
    portable_did = bundle.get("portable_did")
    if not isinstance(portable_did, str) or not portable_did.startswith("did:key:z"):
        raise PortableMigrationError(400, "invalid_did")
    _check_duplicate_did(conn, portable_did, account.id)
    private_jwk = decrypt_portable_key(bundle.get("encrypted_key") or {}, portable_did=portable_did, passphrase=secret)
    if actor_keys.portable_did_from_public_jwk(private_jwk) != portable_did:
        raise PortableMigrationError(400, "invalid_bundle")
    actor_path = _validate_actor_path(bundle.get("actor_path"))
    gateways = _normalize_gateways_list(bundle.get("gateways") or [], conn=conn, origin=origin)
    raw_aliases = bundle.get("aliases") or []
    aliases = _normalize_aliases_list(raw_aliases, conn=conn, account=account, origin=origin)
    validated_followers = _check_followers(bundle.get("followers"))
    validated_following = _check_following(bundle.get("following"))
    validated_blobs = _check_media_blobs(bundle.get("media_blobs"), bundle.get("profile"))
    if client_conn is not None:
        _check_notes(bundle.get("notes") or [])

    actor_keys.import_portable_key(auth_conn, account.id, private_jwk, secret_service, now=now)
    store = accounts_store.AccountStore(conn)
    updated = store.set_portable_identity(account.id, portable_did=portable_did, portable_actor_path=actor_path, gateways=gateways, aliases=aliases, moved_to_iri=None, moved_locked=False, touch_updated_at=True, now=now)

    media_store = _media_store(data_dir, secret_service) if data_dir is not None else None
    raw_profile = bundle.get("profile")
    if media_store is not None and isinstance(raw_profile, dict) and validated_blobs:
        for slot, digest_key in (("avatar", "avatar_digest"), ("header", "header_digest")):
            dig = raw_profile.get(digest_key)
            if isinstance(dig, str) and dig in validated_blobs:
                blob = validated_blobs[dig]
                if blob["kind"] != "image":
                    continue
                media_id = f"pm_{secrets.token_urlsafe(12)}"
                ext = _extension_for_mime(blob["media_type"])
                store_key = f"federation/profile/{account.id}/{media_id}{ext}"
                _run_async(media_store.put(store_key, blob["raw"], blob["media_type"]))
                _record, old_key = profile_media_store.set_profile_media(
                    conn,
                    account_id=account.id,
                    slot=slot,
                    media_id=media_id,
                    store_key=store_key,
                    media_type=blob["media_type"],
                    byte_size=len(blob["raw"]),
                    width=int(blob["width"] or 0),
                    height=int(blob["height"] or 0),
                    blurhash=str(blob["blurhash"] or ""),
                    digest_multibase=dig,
                    now=now,
                )
                if old_key and old_key != store_key:
                    try:
                        _run_async(media_store.delete(old_key))
                    except (MediaStoreError, ValueError):
                        pass
        updated = store.get(account.id)

    salt = store.id_salt()
    followers_added = 0
    for entry in validated_followers:
        _row, created = federation_store.upsert_follower(conn, account_id=account.id, actor_iri=entry["actor_iri"], inbox_iri=entry["inbox_iri"], shared_inbox_iri=entry.get("shared_inbox_iri"), salt=salt, now=now)
        if created:
            followers_added += 1

    following_added = 0
    notes_added = 0
    if client_conn is not None:
        for entry in validated_following:
            actor_iri = entry.get("actor_iri")
            if isinstance(actor_iri, str) and client_conn.execute("SELECT 1 FROM federation_following WHERE account_id=? AND actor_iri=?", (account.id, actor_iri)).fetchone() is not None:
                continue
            state = entry.get("state") if entry.get("state") in ("pending", "accepted", "rejected") else "accepted"
            client_conn.execute(
                "INSERT INTO federation_following (account_id, request, actor_iri, actor_type, inbox_iri, shared_inbox_iri, display_name, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (account.id, entry["request"], actor_iri, entry.get("actor_type"), entry.get("inbox_iri"), entry.get("shared_inbox_iri"), entry.get("display_name"), state, now, now),
            )
            following_added += 1
        notes_added = _restore_notes(
            conn,
            client_conn,
            account=updated,
            salt=salt,
            notes=bundle.get("notes") or [],
            origin=origin,
            media_store=media_store,
            validated_blobs=validated_blobs,
            now=now,
        )
        client_conn.commit()

    federation_store.add_outbox_task(conn, account_id=account.id, kind="update_actor", object_public_id=None, now=now)
    conn.commit()
    return updated, {"notes": notes_added, "followers": followers_added, "following": following_added}


def import_raw_portable_identity(
    conn: sqlite3.Connection,
    auth_conn: sqlite3.Connection,
    *,
    account_id: int,
    origin: str,
    secret_service: SecretService,
    portable_did: Any,
    private_key: Any,
    actor_path: Any,
    previous_gateways: Any = None,
    previous_actor_iri: Any = None,
    now: float,
) -> tuple[accounts_store.Account, dict[str, int]]:
    """Import an external Fedify Collective or raw portable Ed25519 key into an active actor."""
    account = _require_active_actor(conn, account_id)
    private_jwk = parse_raw_private_key(private_key, expected_did=portable_did)
    _check_duplicate_did(conn, str(portable_did), account.id)
    clean_path = _validate_actor_path(actor_path)
    gateways = _normalize_gateways_list([] if previous_gateways is None else previous_gateways, conn=conn, origin=origin)
    aliases = list(account.aliases)
    if previous_actor_iri is not None and str(previous_actor_iri).strip():
        alias = _validate_alias_iri(previous_actor_iri, conn=conn, account=account, origin=origin)
        if alias not in aliases:
            aliases.append(alias)

    actor_keys.import_portable_key(auth_conn, account.id, private_jwk, secret_service, now=now)
    updated = accounts_store.AccountStore(conn).set_portable_identity(
        account.id,
        portable_did=str(portable_did),
        portable_actor_path=clean_path,
        gateways=gateways,
        aliases=aliases,
        moved_to_iri=None,
        moved_locked=False,
        touch_updated_at=True,
        now=now,
    )
    federation_store.add_outbox_task(conn, account_id=account.id, kind="update_actor", object_public_id=None, now=now)
    conn.commit()
    return updated, {"notes": 0, "followers": 0, "following": 0}


def initiate_move(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    origin: str,
    data_dir: Path | None,
    target_actor_iri: Any,
    lock_after_move: bool = True,
    now: float,
) -> accounts_store.Account:
    """Record moved_to_iri, optionally lock the account read-only, and queue outbound Move and update_actor tasks."""
    account = _require_active_actor(conn, account_id)
    account = portable.ensure_account_portable_identity(conn, account, data_dir=data_dir, origin=origin, now=now)
    target = _validate_http_iri(target_actor_iri, origin=origin, error_code="invalid_target")
    own_aliases = portable.actor_iri_aliases(
        origin,
        account.public_id,
        portable_did=account.portable_did,
        portable_actor_path=account.portable_actor_path,
        gateways=account.portable_gateways,
    )
    if target in own_aliases:
        raise PortableMigrationError(400, "self_move")
    target_host = federation_store.iri_host(target)
    if target_host is None or federation_store.blocking_domain(conn, target_host) is not None:
        raise PortableMigrationError(400, "blocked_domain")
    if account.moved_to_iri is not None and account.moved_to_iri != target:
        raise PortableMigrationError(409, "already_moved")
    updated = accounts_store.AccountStore(conn).set_portable_identity(
        account.id,
        moved_to_iri=target,
        moved_locked=bool(lock_after_move),
        touch_updated_at=True,
        now=now,
    )
    federation_store.add_outbox_task(conn, account_id=account.id, kind="move", object_public_id=None, now=now)
    federation_store.add_outbox_task(conn, account_id=account.id, kind="update_actor", object_public_id=None, now=now)
    conn.commit()
    return updated


def unlock_moved_account(conn: sqlite3.Connection, account_id: int, *, now: float) -> accounts_store.Account:
    """Clear moved_locked and moved_to_iri on an active actor and queue update_actor."""
    account = _require_active_actor(conn, account_id)
    updated = accounts_store.AccountStore(conn).set_portable_identity(
        account.id,
        moved_to_iri=None,
        moved_locked=False,
        touch_updated_at=True,
        now=now,
    )
    federation_store.add_outbox_task(conn, account_id=account.id, kind="update_actor", object_public_id=None, now=now)
    conn.commit()
    return updated
