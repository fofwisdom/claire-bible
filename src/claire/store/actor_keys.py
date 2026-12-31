"""Federation actor key pairs in ``auth.db`` table ``actor_keys`` (Fedify sidecar design Sections 7 and 10.2, unit FP1-2).

- Each actor has two key pairs: RSA 2048 for HTTP Signatures and Ed25519 for Object Integrity Proofs.
- The server actor uses ``account_id`` 0. An account ID is 1 or more.
- The actor of a shared knowledge base (KNOWLEDGE_FEDERATION_DESIGN.md Section 9.2, unit KF3) uses a negative ``account_id``: minus the number of the knowledge base (``ensure_kb_actor_keys``, ``load_kb_actor_keys``). A number is never used again, so a new knowledge base never gets the keys of one that was deleted.
- The public key is stored as a JWK in plaintext. The private key is stored as a JWK that ``SecretService`` encrypts with the additional authenticated data ``actor_key|{account_id}|{alg}``. A ciphertext that is moved to a different account or algorithm does not decrypt.
- This module does not write a private key to a log. ``ActorKeyPair`` hides the private JWK in its ``repr``.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

if TYPE_CHECKING:
    from .secrets import SecretService

__all__ = [
    "ACTOR_KEY_ALGS",
    "ALL_ACTOR_KEY_ALGS",
    "MAX_AGENT_KEY_SLOT",
    "MIN_AGENT_KEY_SLOT",
    "MIN_KB_ACTOR_NUMBER",
    "PORTABLE_KEY_ALG",
    "SCRIPTORIUM_ACTOR_ACCOUNT_ID",
    "SERVER_ACTOR_ACCOUNT_ID",
    "ActorKeyPair",
    "decode_base58btc",
    "delete_actor_keys",
    "delete_agent_actor_keys",
    "delete_kb_actor_keys",
    "encode_base58btc",
    "ensure_actor_keys",
    "ensure_agent_actor_keys",
    "ensure_kb_actor_keys",
    "ensure_portable_key",
    "ensure_scriptorium_actor_keys",
    "generate_key_pair",
    "import_portable_key",
    "kb_actor_key_numbers",
    "load_agent_actor_keys",
    "load_agent_public_jwks",
    "load_kb_actor_keys",
    "load_kb_public_jwks",
    "load_actor_keys",
    "load_public_jwks",
    "load_scriptorium_actor_keys",
    "load_scriptorium_public_jwks",
    "portable_did_from_public_jwk",
    "public_key_pem",
]

SERVER_ACTOR_ACCOUNT_ID: Final[int] = 0
SCRIPTORIUM_ACTOR_ACCOUNT_ID: Final[int] = -1
MIN_AGENT_KEY_SLOT: Final[int] = -((1 << 55) - 1)
MAX_AGENT_KEY_SLOT: Final[int] = -2
MIN_KB_ACTOR_NUMBER: Final[int] = 1 << 56
ACTOR_KEY_ALGS: Final[tuple[str, ...]] = ("rsa2048", "ed25519")
PORTABLE_KEY_ALG: Final[str] = "portable_ed25519"
ALL_ACTOR_KEY_ALGS: Final[tuple[str, ...]] = ("rsa2048", "ed25519", "portable_ed25519")
_B58_ALPHABET: Final[str] = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX: Final[dict[str, int]] = {ch: idx for idx, ch in enumerate(_B58_ALPHABET)}


@dataclass(frozen=True, slots=True)
class ActorKeyPair:
    alg: str
    public_jwk: dict[str, str]
    private_jwk: dict[str, str] = field(repr=False)
    created_at: float = 0.0


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_int(value: int) -> str:
    return _b64u(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _b64u_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_base58btc(raw: bytes) -> str:
    """Encode raw bytes in canonical base58-btc format."""
    leading = 0
    for byte in raw:
        if byte == 0:
            leading += 1
        else:
            break
    num = int.from_bytes(raw, "big")
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 58)
        chars.append(_B58_ALPHABET[rem])
    return ("1" * leading) + "".join(reversed(chars))


def decode_base58btc(text: str) -> bytes:
    """Decode a canonical base58-btc string to raw bytes."""
    if not text:
        return b""
    leading = 0
    for ch in text:
        if ch == "1":
            leading += 1
        else:
            break
    num = 0
    for ch in text:
        digit = _B58_INDEX.get(ch)
        if digit is None:
            raise ValueError("invalid base58btc character")
        num = num * 58 + digit
    body = b"" if num == 0 else num.to_bytes((num.bit_length() + 7) // 8, "big")
    raw = (b"\x00" * leading) + body
    if encode_base58btc(raw) != text:
        raise ValueError("non-canonical base58btc encoding")
    return raw


def portable_did_from_public_jwk(public_jwk: dict[str, str]) -> str:
    """Derive the ``did:key:z6Mk...`` identifier from an Ed25519 public JWK."""
    if public_jwk.get("kty") != "OKP" or public_jwk.get("crv") != "Ed25519":
        raise ValueError("portable DID requires an Ed25519 OKP public JWK")
    raw_x = public_jwk.get("x")
    if not isinstance(raw_x, str) or not raw_x:
        raise ValueError("Ed25519 public JWK requires 'x'")
    pub_bytes = _b64u_decode(raw_x)
    if len(pub_bytes) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    return f"did:key:z{encode_base58btc(b'\xed\x01' + pub_bytes)}"


def generate_key_pair(alg: str) -> tuple[dict[str, str], dict[str, str]]:
    """Generate one key pair. Return ``(public JWK, private JWK)``."""
    if alg == "rsa2048":
        numbers = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_numbers()
        public = {"kty": "RSA", "alg": "RS256", "n": _b64u_int(numbers.public_numbers.n), "e": _b64u_int(numbers.public_numbers.e)}
        private = {**public, "d": _b64u_int(numbers.d), "p": _b64u_int(numbers.p), "q": _b64u_int(numbers.q), "dp": _b64u_int(numbers.dmp1), "dq": _b64u_int(numbers.dmq1), "qi": _b64u_int(numbers.iqmp)}
        return public, private
    if alg in ("ed25519", PORTABLE_KEY_ALG):
        key = ed25519.Ed25519PrivateKey.generate()
        public_raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        private_raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        public = {"kty": "OKP", "crv": "Ed25519", "alg": "Ed25519", "x": _b64u(public_raw)}
        return public, {**public, "d": _b64u(private_raw)}
    raise ValueError(f"unknown actor key algorithm: {alg}")


def _aad(account_id: int, alg: str) -> str:
    return f"actor_key|{int(account_id)}|{alg}"


def _check_account_id(account_id: int) -> int:
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id < 0:
        raise ValueError("account_id must be 0 (server actor) or a positive account ID")
    return account_id


def _kb_owner(kb_number: int) -> int:
    """The value of ``account_id`` for the keys of the actor of the shared knowledge base with that number."""
    if isinstance(kb_number, bool) or not isinstance(kb_number, int) or kb_number < 1:
        raise ValueError("the number of a knowledge base is 1 or more")
    return -kb_number


def _check_agent_key_slot(key_slot: int) -> int:
    """Validate that ``key_slot`` lies strictly in ``[-((1 << 55) - 1), -2]``."""
    if isinstance(key_slot, bool) or not isinstance(key_slot, int) or not (MIN_AGENT_KEY_SLOT <= key_slot <= MAX_AGENT_KEY_SLOT):
        raise ValueError("agent key_slot must be between -((1 << 55) - 1) and -2")
    return key_slot


def ensure_scriptorium_actor_keys(conn: sqlite3.Connection, secret_service: SecretService, *, now: float | None = None) -> bool:
    """Ensure RSA 2048 and Ed25519 keys exist for ``@scriptorium`` (slot ``-1``)."""
    return _ensure(conn, SCRIPTORIUM_ACTOR_ACCOUNT_ID, secret_service, now=now)


def load_scriptorium_actor_keys(conn: sqlite3.Connection, secret_service: SecretService) -> list[ActorKeyPair]:
    """Load and decrypt keys for ``@scriptorium`` (slot ``-1``)."""
    return _load(conn, SCRIPTORIUM_ACTOR_ACCOUNT_ID, secret_service)


def load_scriptorium_public_jwks(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Return the public JWKs for ``@scriptorium`` without decrypting private keys."""
    return _load_public_jwks(conn, SCRIPTORIUM_ACTOR_ACCOUNT_ID)


def ensure_agent_actor_keys(conn: sqlite3.Connection, key_slot: int, secret_service: SecretService, *, now: float | None = None) -> bool:
    """Ensure RSA 2048 and Ed25519 keys exist for an agent identity key slot in ``[-((1 << 55) - 1), -2]``."""
    return _ensure(conn, _check_agent_key_slot(key_slot), secret_service, now=now)


def load_agent_actor_keys(conn: sqlite3.Connection, key_slot: int, secret_service: SecretService) -> list[ActorKeyPair]:
    """Load and decrypt keys for an agent identity key slot."""
    return _load(conn, _check_agent_key_slot(key_slot), secret_service)


def load_agent_public_jwks(conn: sqlite3.Connection, key_slot: int) -> dict[str, dict[str, str]]:
    """Return the public JWKs for an agent identity key slot without decrypting private keys."""
    return _load_public_jwks(conn, _check_agent_key_slot(key_slot))


def delete_agent_actor_keys(conn: sqlite3.Connection, key_slot: int) -> int:
    """Delete all keys of a revoked agent identity key slot."""
    with conn:
        return conn.execute("DELETE FROM actor_keys WHERE account_id=?", (_check_agent_key_slot(key_slot),)).rowcount


def ensure_kb_actor_keys(conn: sqlite3.Connection, kb_number: int, secret_service: SecretService, *, now: float | None = None) -> bool:
    """``ensure_actor_keys`` for the actor of a shared knowledge base."""
    return _ensure(conn, _kb_owner(kb_number), secret_service, now=now)


def load_kb_actor_keys(conn: sqlite3.Connection, kb_number: int, secret_service: SecretService) -> list[ActorKeyPair]:
    """``load_actor_keys`` for the actor of a shared knowledge base."""
    return _load(conn, _kb_owner(kb_number), secret_service)


def public_key_pem(public_jwk: dict[str, str]) -> str:
    """The PEM text (SubjectPublicKeyInfo) of an RSA public JWK: the form of ``publicKeyPem`` in an actor document."""
    if public_jwk.get("kty") != "RSA":
        raise ValueError("only an RSA key has this form")

    def _int(value: str) -> int:
        return int.from_bytes(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)), "big")

    key = rsa.RSAPublicNumbers(_int(public_jwk["e"]), _int(public_jwk["n"])).public_key()
    return key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")


def ensure_actor_keys(conn: sqlite3.Connection, account_id: int, secret_service: SecretService, *, now: float | None = None) -> bool:
    """Generate and store the key pairs that the actor does not have. Return ``True`` when this call stored a key.

    An existing key is not replaced.
    """
    return _ensure(conn, _check_account_id(account_id), secret_service, now=now)


def ensure_portable_key(conn: sqlite3.Connection, account_id: int, secret_service: SecretService, *, now: float | None = None) -> tuple[str, bool]:
    """Ensure a personal account has a ``portable_ed25519`` DID keypair and return ``(did, created)``."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id < 1:
        raise ValueError("portable key requires a personal account_id >= 1")
    existing = conn.execute("SELECT public_jwk FROM actor_keys WHERE account_id=? AND alg=?", (account_id, PORTABLE_KEY_ALG)).fetchone()
    if existing is not None:
        return portable_did_from_public_jwk(json.loads(str(existing[0]))), False
    public, private = generate_key_pair(PORTABLE_KEY_ALG)
    sealed = secret_service.encrypt(json.dumps(private, separators=(",", ":")), _aad(account_id, PORTABLE_KEY_ALG))
    created_at = time.time() if now is None else float(now)
    with conn:
        inserted = conn.execute(
            "INSERT OR IGNORE INTO actor_keys(account_id, alg, public_jwk, private_ciphertext, private_nonce, key_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (account_id, PORTABLE_KEY_ALG, json.dumps(public, separators=(",", ":")), sealed.ciphertext, sealed.nonce, sealed.key_version, created_at),
        ).rowcount
    row = conn.execute("SELECT public_jwk FROM actor_keys WHERE account_id=? AND alg=?", (account_id, PORTABLE_KEY_ALG)).fetchone()
    assert row is not None
    return portable_did_from_public_jwk(json.loads(str(row[0]))), inserted > 0


def import_portable_key(conn: sqlite3.Connection, account_id: int, private_jwk: dict[str, Any], secret_service: SecretService, *, now: float | None = None) -> str:
    """Validate and store an imported ``portable_ed25519`` keypair for a personal account and return its ``did:key``."""
    if isinstance(account_id, bool) or not isinstance(account_id, int) or account_id < 1:
        raise ValueError("portable key import requires a personal account_id >= 1")
    if private_jwk.get("kty") != "OKP" or private_jwk.get("crv") != "Ed25519":
        raise ValueError("imported portable key must be an Ed25519 OKP JWK")
    raw_d = private_jwk.get("d")
    if not isinstance(raw_d, str) or not raw_d:
        raise ValueError("imported portable key requires 'd'")
    priv_bytes = _b64u_decode(raw_d)
    if len(priv_bytes) != 32:
        raise ValueError("Ed25519 private key must be 32 bytes")
    priv_obj = ed25519.Ed25519PrivateKey.from_private_bytes(priv_bytes)
    pub_bytes = priv_obj.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    expected_x = _b64u(pub_bytes)
    given_x = private_jwk.get("x")
    if given_x is not None and given_x != expected_x:
        raise ValueError("imported portable JWK public/private mismatch")
    public = {"kty": "OKP", "crv": "Ed25519", "alg": "Ed25519", "x": expected_x}
    private = {**public, "d": _b64u(priv_bytes)}
    sealed = secret_service.encrypt(json.dumps(private, separators=(",", ":")), _aad(account_id, PORTABLE_KEY_ALG))
    created_at = time.time() if now is None else float(now)
    with conn:
        conn.execute(
            """
            INSERT INTO actor_keys(account_id, alg, public_jwk, private_ciphertext, private_nonce, key_version, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, alg) DO UPDATE SET
                public_jwk=excluded.public_jwk,
                private_ciphertext=excluded.private_ciphertext,
                private_nonce=excluded.private_nonce,
                key_version=excluded.key_version,
                created_at=excluded.created_at
            """,
            (account_id, PORTABLE_KEY_ALG, json.dumps(public, separators=(",", ":")), sealed.ciphertext, sealed.nonce, sealed.key_version, created_at),
        )
    return portable_did_from_public_jwk(public)


def _ensure(conn: sqlite3.Connection, account_id: int, secret_service: SecretService, *, now: float | None) -> bool:
    existing = {str(r[0]) for r in conn.execute("SELECT alg FROM actor_keys WHERE account_id=?", (account_id,))}
    missing = [alg for alg in ACTOR_KEY_ALGS if alg not in existing]
    if not missing:
        return False
    rows: list[tuple[Any, ...]] = []
    created_at = time.time() if now is None else float(now)
    for alg in missing:
        public, private = generate_key_pair(alg)
        sealed = secret_service.encrypt(json.dumps(private, separators=(",", ":")), _aad(account_id, alg))
        rows.append((account_id, alg, json.dumps(public, separators=(",", ":")), sealed.ciphertext, sealed.nonce, sealed.key_version, created_at))
    stored = 0
    with conn:
        for row in rows:
            # A concurrent caller can store the same key first. Its key stays.
            stored += conn.execute(
                "INSERT OR IGNORE INTO actor_keys(account_id, alg, public_jwk, private_ciphertext, private_nonce, key_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                row,
            ).rowcount
    return stored > 0


def _load_public_jwks(conn: sqlite3.Connection, account_id: int) -> dict[str, dict[str, str]]:
    rows = conn.execute("SELECT alg, public_jwk FROM actor_keys WHERE account_id=?", (account_id,)).fetchall()
    return {str(alg): json.loads(public_jwk) for alg, public_jwk in rows}


def load_public_jwks(conn: sqlite3.Connection, account_id: int) -> dict[str, dict[str, str]]:
    """Return the public JWK of each stored algorithm. This function does not decrypt."""
    return _load_public_jwks(conn, _check_account_id(account_id))


def load_kb_public_jwks(conn: sqlite3.Connection, kb_number: int) -> dict[str, dict[str, str]]:
    """Return the public JWK of each stored algorithm of a shared knowledge base actor. This function does not decrypt."""
    return _load_public_jwks(conn, _kb_owner(kb_number))


def load_actor_keys(conn: sqlite3.Connection, account_id: int, secret_service: SecretService) -> list[ActorKeyPair]:
    """Return the decrypted key pairs of the actor in the order of ``ACTOR_KEY_ALGS``. The list is empty when the actor has no keys.

    Raises ``SecretDecryptionError`` when a ciphertext does not belong to its row.
    """
    return _load(conn, _check_account_id(account_id), secret_service)


def _load(conn: sqlite3.Connection, account_id: int, secret_service: SecretService) -> list[ActorKeyPair]:
    rows = conn.execute(
        "SELECT alg, public_jwk, private_ciphertext, private_nonce, key_version, created_at FROM actor_keys WHERE account_id=?",
        (account_id,),
    ).fetchall()
    pairs: list[ActorKeyPair] = []
    for alg, public_jwk, ciphertext, nonce, key_version, created_at in sorted(rows, key=lambda r: ALL_ACTOR_KEY_ALGS.index(str(r[0]))):
        plaintext = secret_service.decrypt(bytes(ciphertext), bytes(nonce), _aad(account_id, str(alg)), int(key_version))
        pairs.append(ActorKeyPair(alg=str(alg), public_jwk=json.loads(public_jwk), private_jwk=json.loads(plaintext), created_at=float(created_at)))
    return pairs


def delete_actor_keys(conn: sqlite3.Connection, account_id: int) -> int:
    """Delete all keys of the actor. Return the number of deleted rows."""
    with conn:
        return conn.execute("DELETE FROM actor_keys WHERE account_id=?", (_check_account_id(account_id),)).rowcount


def kb_actor_key_numbers(conn: sqlite3.Connection) -> list[int]:
    """The numbers of the knowledge base actors that have keys (``account_id <= -(1 << 56)``, excluding ``-1`` scriptorium and agent key slots)."""
    return [-int(row[0]) for row in conn.execute("SELECT DISTINCT account_id FROM actor_keys WHERE account_id <= ? ORDER BY account_id DESC", (-MIN_KB_ACTOR_NUMBER,)).fetchall()]


def delete_kb_actor_keys(conn: sqlite3.Connection, kb_number: int) -> int:
    """Delete the keys of the actor of a shared knowledge base that is gone. Return the number of deleted rows."""
    with conn:
        return conn.execute("DELETE FROM actor_keys WHERE account_id=?", (_kb_owner(kb_number),)).rowcount
