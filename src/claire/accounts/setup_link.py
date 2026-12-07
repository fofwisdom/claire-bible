"""The one-time setup link of the first administrator (docs/implementation/ACCOUNTS.md Section 5.1, owner decision of 2026-12-07).

A new server has no credential: the administrator account has no USERNAME and no password, and ``/setup`` opens only for a session of that account. The host command ``claire setup-link`` makes a link, and ``GET /setup/link?token=…`` changes the link into that session one time.

Rules:

- The token is 32 random bytes (256 bits) from ``secrets``. A person cannot guess it, thus the route has no attempt limit.
- The server keeps only the SHA-256 digest of the token, in ``data/auth/setup_link.json`` (mode 0600). The file gives no usable link to a person who reads it.
- One link is valid at a time: a new link replaces the file, thus the link before it stops.
- A link stops after ``SETUP_LINK_TTL_SECONDS``, or at its first use. The removal of the file is the use: when two requests come with the same token, only the request that removes the file gets a session.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from ..store import auth_db

SETUP_LINK_PATH = "/setup/link"
# Time that a link stays valid. The operator makes a new link with `claire setup-link` when the reverse proxy is not ready in this time.
SETUP_LINK_TTL_SECONDS = 3600
# Fixed maximum age of the session that a link gives. The completion of /setup replaces this session with a usual session.
SETUP_SESSION_MAX_AGE_SECONDS = 3600
_FILE_NAME = "setup_link.json"
_DIGEST_PREFIX = "sha256:"
# A token from `secrets.token_urlsafe(32)` has 43 characters. A longer value is not a token of this module.
_MAX_TOKEN_LENGTH = 128


def setup_link_file(data_dir: Path | str) -> Path:
    """The file that holds the digest of the valid link, next to ``auth.db``."""
    return auth_db.auth_db_path(Path(data_dir)).parent / _FILE_NAME


def _digest(token: str) -> str:
    return _DIGEST_PREFIX + hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(data_dir: Path | str, *, now: float | None = None) -> tuple[str, float]:
    """Make a new token, replace the stored digest, and return ``(token, expires_at)``. The token is not stored and cannot be read again."""
    when = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    expires_at = when + SETUP_LINK_TTL_SECONDS
    path = setup_link_file(data_dir)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{_FILE_NAME}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"digest": _digest(token), "expires_at": expires_at}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return token, expires_at


def consume(data_dir: Path | str, token: str, *, now: float | None = None) -> bool:
    """Use the link of ``token``. True only for the one request that removes the stored digest of a valid token that is not expired."""
    if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LENGTH:
        return False
    path = setup_link_file(data_dir)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict):
        return False
    stored = record.get("digest")
    expires_at = record.get("expires_at")
    if not isinstance(stored, str) or not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        return False
    if not hmac.compare_digest(stored.encode("utf-8"), _digest(token).encode("utf-8")):
        return False
    when = time.time() if now is None else now
    try:
        os.unlink(path)
    except FileNotFoundError:
        # A different request used the link first.
        return False
    return when < expires_at


def discard(data_dir: Path | str) -> None:
    """Remove the stored digest. The setup is complete, thus no link has a function."""
    try:
        os.unlink(setup_link_file(data_dir))
    except FileNotFoundError:
        pass
