"""Shared helpers for FEP-ef61 and FEP-fe34 portable ActivityPub identifiers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ..core import ids
from ..store import actor_keys
from ..store import federation as federation_store

AP_GATEWAY_PREFIX = "/.well-known/apgateway/"
AP_URI_SCHEME = "ap://"
AP_EF61_SCHEME = "ap+ef61://"


@dataclass(frozen=True, slots=True)
class PortableUriParts:
    """Parsed parts of a Compatible Identifier or compact ``ap://`` URI."""

    did: str
    path: str
    gateway_origin: str | None


def _valid_did(did: str) -> bool:
    if not did.startswith("did:") or len(did) <= 5:
        return False
    parts = did.split(":", 2)
    if len(parts) < 3 or not parts[1] or not parts[2]:
        return False
    return all(32 < ord(ch) < 127 and ch not in "/?#\\" for ch in did)


def _normalize_path(path: str | None) -> str:
    if not path:
        return ""
    text = path if path.startswith("/") else f"/{path}"
    if text != "/" and text.endswith("/"):
        return text.rstrip("/")
    return text


def parse_portable_uri(uri: str | None) -> PortableUriParts | None:
    """Parse an HTTPS Compatible Identifier, ``ap://``, or ``ap+ef61://`` URI, or return ``None``."""
    if not isinstance(uri, str):
        return None
    text = uri.strip()
    if not text or any(ord(ch) <= 32 for ch in text):
        return None
    lower = text.lower()
    if lower.startswith((AP_URI_SCHEME, AP_EF61_SCHEME)):
        after = text.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]
        raw_did, sep, tail = after.partition("/")
        did = unquote(raw_did)
        if not _valid_did(did):
            return None
        path = _normalize_path(f"/{tail}" if sep else "")
        return PortableUriParts(did=did, path=path, gateway_origin=None)
    if not lower.startswith(("https://", "http://")):
        return None
    if federation_store.iri_host(text) is None:
        return None
    parsed = urlsplit(text)
    if not parsed.path.startswith(AP_GATEWAY_PREFIX):
        return None
    rest = parsed.path[len(AP_GATEWAY_PREFIX):]
    raw_did, sep, tail = rest.partition("/")
    did = unquote(raw_did)
    if not _valid_did(did):
        return None
    path = _normalize_path(f"/{tail}" if sep else "")
    gateway_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return PortableUriParts(did=did, path=path, gateway_origin=gateway_origin)


def sha256_multibase(data: bytes) -> str:
    """Compute the canonical ``z`` base58-btc SHA-256 multihash for media bytes."""
    return f"z{actor_keys.encode_base58btc(b'\x12\x20' + hashlib.sha256(data).digest())}"


def decode_sha256_multibase(value: str | None) -> bytes | None:
    """Decode a canonical ``z`` base58-btc SHA-256 multihash into its 32-byte digest, or return ``None``."""
    if not isinstance(value, str) or not value.startswith("z") or len(value) < 40 or len(value) > 128:
        return None
    try:
        raw = actor_keys.decode_base58btc(value[1:])
    except ValueError:
        return None
    if len(raw) != 34 or raw[:2] != b"\x12\x20":
        return None
    return raw[2:]


def is_valid_sha256_multibase(value: str | None) -> bool:
    """Return True when value is a canonical z base58-btc SHA-256 multihash."""
    return decode_sha256_multibase(value) is not None


def extract_hashlink_digest(url: str | None) -> str | None:
    """Extract the canonical ``z`` SHA-256 multibase digest from ``https://{host}/.well-known/apgateway/hl:{digest}`` or ``hl:{digest}``."""
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text or any(ord(ch) <= 32 or ord(ch) == 127 for ch in text):
        return None
    if text.startswith("hl:"):
        candidate = text[3:].split("?", 1)[0].split("#", 1)[0]
        return candidate if is_valid_sha256_multibase(candidate) else None
    if not text.lower().startswith(("https://", "http://")):
        return None
    if federation_store.iri_host(text) is None:
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    hl_prefix = f"{AP_GATEWAY_PREFIX}hl:"
    if not parsed.path.startswith(hl_prefix):
        return None
    tail = parsed.path[len(hl_prefix):]
    if "/" in tail:
        return None
    candidate = unquote(tail)
    return candidate if is_valid_sha256_multibase(candidate) else None


def hashlink_gateway_url(gateway: str, digest: str) -> str:
    """Build ``https://{host}/.well-known/apgateway/hl:{digest}`` from a gateway origin and multibase digest."""
    if not is_valid_sha256_multibase(digest):
        raise ValueError(f"invalid hashlink digest: {digest!r}")
    if not isinstance(gateway, str):
        raise ValueError("gateway must be a string")
    text = gateway.strip()
    if not text or any(ord(ch) <= 32 or ord(ch) == 127 for ch in text):
        raise ValueError(f"invalid gateway origin: {gateway!r}")
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"invalid gateway origin: {gateway!r}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment or federation_store.iri_host(text) is None:
        raise ValueError(f"invalid gateway origin: {gateway!r}")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return f"{origin}{AP_GATEWAY_PREFIX}hl:{digest}"


def canonical_ap_uri(did: str, path: str | None) -> str:
    """Build a canonical ``ap://{did}{path}`` URI from a DID and optional path."""
    return f"ap://{did}{_normalize_path(path)}"


def canonical_actor_block_iri(iri: str) -> str:
    """Normalize a portable actor URI to ``ap://{did}{path}``, or return the trimmed IRI."""
    parts = parse_portable_uri(iri)
    if parts is None:
        return iri.strip()
    return canonical_ap_uri(parts.did, parts.path)


def same_actor_id(first: str | None, second: str | None, *, conn: sqlite3.Connection | None = None, origin: str | None = None) -> bool:
    """Return True when two actor IRIs identify the same ActivityPub actor (exact, canonical ``ap://``, or same local actor)."""
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    a, b = first.strip(), second.strip()
    if not a or not b:
        return False
    if a == b:
        return True
    if canonical_actor_block_iri(a) == canonical_actor_block_iri(b):
        return True
    if conn is not None and origin is not None:
        pid_a = local_actor_public_id(conn, origin, a)
        if pid_a is not None:
            pid_b = local_actor_public_id(conn, origin, b)
            return pid_b is not None and pid_a == pid_b
    return False


def compatible_uri(origin: str, did: str, path: str | None) -> str:
    """Build an HTTPS Compatible Identifier ``https://{origin}/.well-known/apgateway/{did}{path}``."""
    return f"{origin.rstrip('/')}{AP_GATEWAY_PREFIX}{did}{_normalize_path(path)}"


def default_portable_actor_path(public_id: int) -> str:
    """Return the default portable actor path ``/ap/actors/{public_id}`` for a local account."""
    return f"/ap/actors/{ids.format_public_id(int(public_id))}"


def default_portable_object_path(public_id: int) -> str:
    """Return the default portable object path ``/ap/objects/{public_id}`` for a local object."""
    return f"/ap/objects/{ids.format_public_id(int(public_id))}"


def account_portable_actor_iri(account: Any, origin: str) -> str:
    """Return the Compatible Identifier for ``account`` when portable, else its classic actor IRI."""
    base = origin.rstrip("/")
    portable_did = getattr(account, "portable_did", None)
    if portable_did and base:
        actor_path = getattr(account, "portable_actor_path", None) or default_portable_actor_path(int(account.public_id))
        return compatible_uri(base, str(portable_did), str(actor_path))
    return f"{base}/ap/actors/{ids.format_public_id(int(account.public_id))}"


def object_portable_path(public_id: int, *, portable_did: str | None = None, portable_path: str | None = None) -> str:
    """Return the Compatible Identifier path ``/.well-known/apgateway/{did}{path}`` when portable, else ``/ap/objects/{public_id}``."""
    if portable_did:
        return f"{AP_GATEWAY_PREFIX}{portable_did}{_normalize_path(portable_path or default_portable_object_path(public_id))}"
    return default_portable_object_path(public_id)


def object_portable_iri(origin: str, public_id: int, *, portable_did: str | None = None, portable_path: str | None = None) -> str:
    """Return the Compatible Identifier for a local object when portable, else its classic object IRI."""
    base = origin.rstrip("/")
    if portable_did and base:
        return compatible_uri(base, portable_did, portable_path or default_portable_object_path(public_id))
    return f"{base}/ap/objects/{ids.format_public_id(int(public_id))}"


def actor_iri_aliases(origin: str, public_id: int, *, portable_did: str | None = None, portable_actor_path: str | None = None, gateways: tuple[str, ...] | list[str] = ()) -> set[str]:
    """Return all valid local classic, Compatible Identifier, and ``ap://`` IRIs for one actor."""
    base = origin.rstrip("/")
    formatted_id = ids.format_public_id(int(public_id))
    out: set[str] = {f"{base}/ap/actors/{formatted_id}"}
    if portable_did:
        actor_path = _normalize_path(portable_actor_path or default_portable_actor_path(public_id))
        out.add(canonical_ap_uri(portable_did, actor_path))
        if base:
            out.add(compatible_uri(base, portable_did, actor_path))
        for gw in gateways:
            if isinstance(gw, str) and gw.strip():
                out.add(compatible_uri(gw.strip(), portable_did, actor_path))
    return out


def _allowed_gateway(origin: str, gateway_origin: str | None, gateways_json: Any) -> bool:
    if gateway_origin is None:
        return True
    norm_origin = origin.rstrip("/").lower()
    if gateway_origin == norm_origin:
        return True
    if not isinstance(gateways_json, str) or not gateways_json:
        return False
    try:
        loaded = json.loads(gateways_json)
    except json.JSONDecodeError:
        return False
    if not isinstance(loaded, list):
        return False
    return any(isinstance(item, str) and item.rstrip("/").lower() == gateway_origin for item in loaded)


def _parse_positive_public_id(segment: str) -> int | None:
    try:
        return ids.parse_public_id(segment)
    except ValueError:
        return None


def local_actor_public_id(conn: sqlite3.Connection | None, origin: str, iri: str | None, *, allow_inbox: bool = False) -> int | None:
    """Resolve a local classic or portable actor IRI (and optional ``/inbox``) to its numeric public ID."""
    if not isinstance(iri, str) or not iri:
        return None
    base = origin.rstrip("/")
    classic_prefix = f"{base}/ap/actors/"
    if iri.startswith(classic_prefix):
        tail = iri[len(classic_prefix):]
        if allow_inbox and tail.endswith("/inbox"):
            tail = tail[:-6]
        return _parse_positive_public_id(tail)
    if conn is None:
        return None
    parts = parse_portable_uri(iri)
    if parts is None:
        return None
    row = conn.execute("SELECT public_id, portable_actor_path, portable_gateways_json FROM accounts WHERE portable_did=?", (parts.did,)).fetchone()
    if row is None or not _allowed_gateway(origin, parts.gateway_origin, row[2]):
        return None
    public_id = int(row[0])
    actor_path = _normalize_path(None if row[1] is None else str(row[1])) or default_portable_actor_path(public_id)
    candidate_path = parts.path
    if allow_inbox and candidate_path.endswith("/inbox"):
        candidate_path = _normalize_path(candidate_path[:-6] or "/")
    return public_id if candidate_path == actor_path else None


def local_object_public_id(conn: sqlite3.Connection | None, origin: str, iri: str | None, *, client_conn: sqlite3.Connection | None = None) -> int | None:
    """Resolve a local classic or portable object/note IRI to its numeric public ID."""
    if not isinstance(iri, str) or not iri:
        return None
    base = origin.rstrip("/")
    classic_prefix = f"{base}/ap/objects/"
    if iri.startswith(classic_prefix):
        return _parse_positive_public_id(iri[len(classic_prefix):])
    if conn is None:
        return None
    parts = parse_portable_uri(iri)
    if parts is None:
        return None
    row = conn.execute("SELECT id, portable_gateways_json FROM accounts WHERE portable_did=?", (parts.did,)).fetchone()
    if row is None or not _allowed_gateway(origin, parts.gateway_origin, row[1]):
        return None
    account_id = int(row[0])
    obj_row = conn.execute("SELECT public_id FROM federation_objects WHERE account_id=? AND portable_path=?", (account_id, parts.path)).fetchone()
    if obj_row is not None:
        return int(obj_row[0])
    if client_conn is not None:
        note_row = client_conn.execute("SELECT public_id FROM federation_notes WHERE account_id=? AND portable_path=?", (account_id, parts.path)).fetchone()
        if note_row is not None:
            return int(note_row[0])
    if parts.path.startswith("/ap/objects/"):
        pid = _parse_positive_public_id(parts.path[len("/ap/objects/"):])
        if pid is None:
            return None
        obj_owner = conn.execute("SELECT account_id FROM federation_objects WHERE public_id=?", (pid,)).fetchone()
        if obj_owner is not None:
            return pid if int(obj_owner[0]) == account_id else None
        rend_owner = conn.execute("SELECT o.account_id FROM federation_rendition_objects r JOIN federation_objects o ON o.public_id=r.parent_public_id WHERE r.public_id=?", (pid,)).fetchone()
        if rend_owner is not None:
            return pid if int(rend_owner[0]) == account_id else None
        if client_conn is not None:
            return pid if client_conn.execute("SELECT 1 FROM federation_notes WHERE public_id=? AND account_id=?", (pid, account_id)).fetchone() is not None else None
        return pid
    return None


def resolve_portable_resource(conn: sqlite3.Connection, *, client_conn: sqlite3.Connection | None, did: str, path: str) -> tuple[str, int, int] | tuple[str, float] | None:
    """Resolve ``(did, path)`` for ``/internal/federation/v1/portable``.

    Returns ``("actor"|"note"|"object", public_id, actor_public_id)``, ``("gone", gone_at)``, or ``None``.
    """
    norm_path = _normalize_path(path)
    if not _valid_did(did) or not norm_path:
        return None
    row = conn.execute("SELECT id, public_id, role, status, username, portable_actor_path FROM accounts WHERE portable_did=?", (did,)).fetchone()
    if row is None:
        return None
    account_id, actor_public_id, role, status, username, raw_actor_path = int(row[0]), int(row[1]), str(row[2]), str(row[3]), row[4], row[5]
    expected_actor_path = _normalize_path(None if raw_actor_path is None else str(raw_actor_path)) or default_portable_actor_path(actor_public_id)
    if norm_path == expected_actor_path:
        tomb = federation_store.get_tombstone(conn, actor_public_id)
        if tomb is not None and tomb.kind == "actor":
            return ("gone", tomb.gone_at)
        if role in ("admin", "member") and status == "active" and username is not None:
            return ("actor", actor_public_id, actor_public_id)
        return None

    active_actor = role in ("admin", "member") and status == "active" and username is not None
    obj_row = conn.execute("SELECT public_id, portable_path FROM federation_objects WHERE account_id=? AND portable_path=?", (account_id, norm_path)).fetchone()
    if obj_row is not None:
        obj_pid = int(obj_row[0])
        tomb = federation_store.get_tombstone(conn, obj_pid)
        if tomb is not None and tomb.kind == "object":
            return ("gone", tomb.gone_at)
        return ("object", obj_pid, actor_public_id) if active_actor else None

    note_row = None if client_conn is None else client_conn.execute("SELECT public_id, deleted_at FROM federation_notes WHERE account_id=? AND portable_path=?", (account_id, norm_path)).fetchone()
    if note_row is not None:
        note_pid = int(note_row[0])
        if note_row[1] is not None:
            return ("gone", float(note_row[1]))
        return ("note", note_pid, actor_public_id) if active_actor else None

    if norm_path.startswith("/ap/objects/"):
        pid = _parse_positive_public_id(norm_path[len("/ap/objects/"):])
        if pid is not None:
            tomb = federation_store.get_tombstone(conn, pid)
            if tomb is not None and tomb.kind == "object":
                return ("gone", tomb.gone_at)
            owned = conn.execute(
                "SELECT public_id, portable_path FROM federation_objects WHERE public_id=? AND account_id=?",
                (pid, account_id),
            ).fetchone()
            if owned is not None and (owned[1] is None or _normalize_path(str(owned[1])) == norm_path):
                return ("object", pid, actor_public_id) if active_actor else None
            rendition_owned = conn.execute(
                "SELECT 1 FROM federation_rendition_objects r JOIN federation_objects o ON o.public_id=r.parent_public_id WHERE r.public_id=? AND o.account_id=?",
                (pid, account_id),
            ).fetchone()
            if rendition_owned is not None:
                return ("object", pid, actor_public_id) if active_actor else None
            note_default = None if client_conn is None else client_conn.execute(
                "SELECT deleted_at, portable_path FROM federation_notes WHERE public_id=? AND account_id=?",
                (pid, account_id),
            ).fetchone()
            if note_default is not None and (note_default[1] is None or _normalize_path(str(note_default[1])) == norm_path):
                if note_default[0] is not None:
                    return ("gone", float(note_default[0]))
                return ("note", pid, actor_public_id) if active_actor else None
    return None


def _main_db_path(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if str(row[1]) == "main":
            raw = str(row[2] or "")
            if raw and raw != ":memory:":
                return Path(raw)
    return None


def ensure_account_portable_identity(
    conn: sqlite3.Connection,
    account: Any,
    *,
    data_dir: Path | str | None = None,
    origin: str = "",
    now: float | None = None,
) -> Any:
    """Provision ``portable_did``, path, and gateways for an active personal account when ``auth.db`` exists."""
    if account is None or int(account.id) < 1 or account.status != "active" or not account.username:
        return account
    norm_origin = origin.rstrip("/")
    needs_key = account.portable_did is None
    needs_path = account.portable_actor_path is None
    needs_gateways = bool(norm_origin) and not account.portable_gateways
    if not (needs_key or needs_path or needs_gateways):
        return account
    db_path = _main_db_path(conn)
    base_dir = Path(data_dir) if data_dir is not None else (db_path.parent if db_path is not None else None)
    if base_dir is None:
        return account
    from ..store import accounts as accounts_store
    from ..store import actor_keys, auth_db
    from ..store import db as dbm
    from ..store.secrets import get_secret_service

    auth_path = auth_db.auth_db_path(base_dir)
    if not auth_path.is_file():
        return account
    did = account.portable_did
    if did is None:
        secret_service = get_secret_service(base_dir / "auth" / "master.key")
        auth = auth_db.connect_auth_db(auth_path)
        try:
            did, _created = actor_keys.ensure_portable_key(auth, int(account.id), secret_service, now=now)
        finally:
            auth.close()
    actor_path = account.portable_actor_path or default_portable_actor_path(account.public_id)
    gateways = list(account.portable_gateways) if account.portable_gateways else ([norm_origin] if norm_origin else [])
    query_only = bool(conn.execute("PRAGMA query_only").fetchone()[0])
    if query_only:
        if db_path is None:
            return account
        wstore = accounts_store.AccountStore(dbm.connect_existing(db_path))
        try:
            return wstore.set_portable_identity(int(account.id), portable_did=did, portable_actor_path=actor_path, gateways=gateways)
        finally:
            wstore.conn.close()
    cleaned_gateways = [str(item).strip() for item in gateways if isinstance(item, str) and item.strip()]
    gateways_json = json.dumps(list(dict.fromkeys(cleaned_gateways))) if cleaned_gateways else None
    was_in_tx = conn.in_transaction
    conn.execute(
        "UPDATE accounts SET portable_did=?, portable_actor_path=?, portable_gateways_json=? WHERE id=?",
        (did, actor_path, gateways_json, int(account.id)),
    )
    if not was_in_tx:
        conn.commit()
    return accounts_store.AccountStore(conn).get(int(account.id))
