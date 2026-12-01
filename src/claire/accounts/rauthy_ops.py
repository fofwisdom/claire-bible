"""Rauthy Admin API operations for email sync, fresh bootstrap, existing-server cutover, and secret scrubbing."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import string
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from ..accounts import username_policy
from ..store import accounts as accounts_store
from ..store import auth_db
from ..store import db as dbm
from ..store.secrets import get_secret_service

log = logging.getLogger("claire.accounts.rauthy_ops")

BOOTSTRAP_PENDING_EMAIL = "bootstrap-pending@claire.invalid"
HANDLE_FALLBACK_DOMAIN = "claire.local"
DEFAULT_RAUTHY_INTERNAL_URL = "http://rauthy:8080"
DEFAULT_RAUTHY_PROVIDER_ID = "rauthy"
DEFAULT_RAUTHY_CLIENT_ID = "claire"
DEFAULT_ADMIN_GROUP = "claire-admins"
RAUTHY_ADMIN_ROLE = "rauthy_admin"
REQUIRED_RAUTHY_SCOPES: tuple[str, ...] = ("offline_access", "readonly", "write")
CLIENT_ALLOWED_SCOPES: tuple[str, ...] = ("openid", "email", "profile", "offline_access", "groups")
CLIENT_DEFAULT_SCOPES: tuple[str, ...] = ("openid", "email", "profile")
_SAFE_PASSWORD_SYMBOLS = "-_!@#%^&*"

# Native Rauthy client branding aligned with Claire theme.css and console_ui.css tokens.
CLAIRE_RAUTHY_THEME: dict[str, Any] = {
    "light": {
        "text": [213, 13, 22],
        "text_high": [213, 13, 14],
        "bg": [0, 0, 100],
        "bg_high": [210, 24, 95],
        "action": [212, 92, 45],
        "accent": [213, 94, 35],
        "error": [356, 72, 47],
        "btn_text": "#ffffff",
        "theme_sun": "hsla(var(--action) / .7)",
        "theme_moon": "hsla(var(--accent) / .85)",
    },
    "dark": {
        "text": [213, 13, 86],
        "text_high": [210, 25, 95],
        "bg": [218, 22, 7],
        "bg_high": [215, 21, 11],
        "action": [212, 100, 67],
        "accent": [212, 98, 61],
        "error": [3, 93, 63],
        "btn_text": "hsl(var(--bg))",
        "theme_sun": "hsla(var(--action) / .7)",
        "theme_moon": "hsla(var(--accent) / .85)",
    },
    "border_radius": "0.375rem",
}

# The password policy that Claire gives to Rauthy when the server has no recorded policy (first deployment). The server administrator changes the policy on `/admin/idp`. None switches a rule off.
DEFAULT_RAUTHY_PASSWORD_POLICY: dict[str, int | None] = {
    "length_min": auth_db.MIN_PASSWORD_LENGTH,
    "length_max": 128,
    "include_lower_case": 1,
    "include_upper_case": 1,
    "include_digits": 1,
    "include_special": 1,
    "valid_days": None,
    "not_recently_used": 2,
}

# The value range of each field of `PUT /auth/v1/password_policy` (measured with Rauthy 0.37.2: a value out of the range gives 400, and 0 is not a permitted value for an optional field). The lower limit of `length_min` is the minimum length of Claire, because the password forms of Claire refuse a shorter password.
RAUTHY_PASSWORD_POLICY_REQUIRED_RANGES: dict[str, tuple[int, int]] = {
    "length_min": (auth_db.MIN_PASSWORD_LENGTH, 128),
    "length_max": (auth_db.MIN_PASSWORD_LENGTH, 128),
}
RAUTHY_PASSWORD_POLICY_OPTIONAL_RANGES: dict[str, tuple[int, int]] = {
    "include_lower_case": (1, 32),
    "include_upper_case": (1, 32),
    "include_digits": (1, 32),
    "include_special": (1, 32),
    "valid_days": (1, 3650),
    "not_recently_used": (1, 10),
}
_PASSWORD_POLICY_CLASS_FIELDS = ("include_lower_case", "include_upper_case", "include_digits", "include_special")

_PASSWORD_PLAIN_LINE_RE = re.compile(r"^\s*password_plain\s*=")


class RauthyOpsError(RuntimeError):
    """Error raised when a Rauthy Admin API or cutover operation fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "rauthy_error",
    ) -> None:
        super().__init__(message)
        self.status_code: int | None = status_code
        self.code: str = code
        # The policy field that `normalize_rauthy_password_policy` refused.
        self.field: str | None = None


def _rauthy_auth_dir(data_dir: Path | str) -> Path:
    return Path(data_dir) / "auth" / "rauthy"


def _bootstrap_meta_path(data_dir: Path | str) -> Path:
    return _rauthy_auth_dir(data_dir) / "admin_bootstrap.json"


def _password_policy_path(data_dir: Path | str) -> Path:
    return _rauthy_auth_dir(data_dir) / "password_policy.json"


def _normalize_rauthy_base_url(url: str | None) -> str:
    clean = str(url or "").strip().rstrip("/")
    if clean.endswith("/auth/v1"):
        clean = clean[:-8].rstrip("/")
    return clean


def _load_bootstrap_meta(data_dir: Path | str) -> dict[str, Any]:
    path = _bootstrap_meta_path(data_dir)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RauthyOpsError(f"Invalid JSON in {path}: {exc}", code="rauthy_error") from exc
    return loaded if isinstance(loaded, dict) else {}


def _atomic_write_private(path: Path, content: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp_fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def load_rauthy_ops_credentials(data_dir: Path) -> tuple[str, str] | None:
    """Return `(api_key_name, api_key_secret)` from `admin_bootstrap.json`, or None when unavailable."""
    path = _bootstrap_meta_path(data_dir)
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict):
        return None
    key_name = str(loaded.get("api_key_name") or "").strip()
    key_secret = str(loaded.get("api_key_secret") or "").strip()
    if not key_name or not key_secret:
        return None
    return (key_name, key_secret)


def resolve_rauthy_internal_backchannel_url(data_dir: Path | None, issuer: str | None) -> str | None:
    """Return the container-internal Rauthy URL when `issuer` matches the co-located Rauthy public host."""
    raw_internal = os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL", "").strip()
    if not raw_internal or raw_internal.lower() in {"0", "off", "false", "none"} or data_dir is None:
        return None
    clean_issuer = str(issuer or "").strip()
    if not clean_issuer:
        return None
    try:
        meta = _load_bootstrap_meta(Path(data_dir))
    except RauthyOpsError:
        return None
    pub_url = str(meta.get("pub_url") or "").strip()
    if not pub_url:
        return None
    pub_parsed = urlsplit(pub_url if "://" in pub_url else f"https://{pub_url}")
    iss_parsed = urlsplit(clean_issuer)
    pub_host = (pub_parsed.hostname or "").strip().lower().rstrip(".")
    iss_host = (iss_parsed.hostname or "").strip().lower().rstrip(".")
    if not pub_host or iss_host != pub_host:
        return None
    if pub_parsed.port is not None:
        iss_port = iss_parsed.port or (443 if iss_parsed.scheme == "https" else 80)
        if iss_port != pub_parsed.port:
            return None
    return _normalize_rauthy_base_url(raw_internal) or None


def rewrite_backchannel_url(url: str, *, public_issuer: str, internal_base_url: str | None) -> str:
    """Rewrite a public Rauthy URL origin to the Docker-internal origin for backchannel requests."""
    if not internal_base_url or not public_issuer:
        return url
    target = urlsplit(url)
    pub = urlsplit(public_issuer)
    internal = urlsplit(internal_base_url)
    if target.scheme == pub.scheme and target.netloc.lower() == pub.netloc.lower() and internal.scheme and internal.netloc:
        return urlunsplit((internal.scheme, internal.netloc, target.path, target.query, target.fragment))
    return url


def scrub_rauthy_plaintext_passwords(data_dir: Path) -> None:
    """Remove plaintext bootstrap admin passwords from Rauthy config.toml and admin_bootstrap.json (mode 0600)."""
    auth_dir = _rauthy_auth_dir(data_dir)
    config_path = auth_dir / "config.toml"
    if config_path.is_file():
        raw_lines = config_path.read_text(encoding="utf-8").splitlines(keepends=True)
        filtered = [line for line in raw_lines if not _PASSWORD_PLAIN_LINE_RE.match(line)]
        _atomic_write_private(config_path, "".join(filtered))

    meta_path = _bootstrap_meta_path(data_dir)
    if meta_path.is_file():
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cleaned = {k: v for k, v in loaded.items() if k != "admin_password"}
            _atomic_write_private(meta_path, json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n")


def normalize_rauthy_password_policy(raw: Any) -> dict[str, int | None]:
    """Check a password policy and return it with all fields. An optional field with None, an empty string, or 0 is off. Raise `RauthyOpsError` (`invalid_password_policy`, 400) with the field name in `field` when a value is not permitted."""

    def _reject(field: str, detail: str) -> RauthyOpsError:
        err = RauthyOpsError(f"Password policy field {field!r} {detail}.", status_code=400, code="invalid_password_policy")
        err.field = field
        return err

    def _integer(field: str, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise _reject(field, "must be an integer")
        try:
            return int(str(value).strip(), 10)
        except ValueError:
            raise _reject(field, "must be an integer") from None

    if not isinstance(raw, Mapping):
        raise _reject("policy", "must be an object")
    policy: dict[str, int | None] = {}
    for field, (low, high) in RAUTHY_PASSWORD_POLICY_REQUIRED_RANGES.items():
        value = raw.get(field)
        if value is None or value == "":
            raise _reject(field, "is necessary")
        number = _integer(field, value)
        if not low <= number <= high:
            raise _reject(field, f"must be from {low} to {high}")
        policy[field] = number
    for field, (low, high) in RAUTHY_PASSWORD_POLICY_OPTIONAL_RANGES.items():
        value = raw.get(field)
        if value is None or value == "":
            policy[field] = None
            continue
        number = _integer(field, value)
        if number == 0:
            policy[field] = None
            continue
        if not low <= number <= high:
            raise _reject(field, f"must be 0 (off) or from {low} to {high}")
        policy[field] = number
    length_min, length_max = policy["length_min"], policy["length_max"]
    assert length_min is not None and length_max is not None
    if length_max < length_min:
        raise _reject("length_max", "must not be less than length_min")
    # Rauthy 0.37.2 accepts a policy that no password can obey (more necessary characters than the maximum length). Claire refuses it.
    if sum(policy[field] or 0 for field in _PASSWORD_POLICY_CLASS_FIELDS) > length_max:
        raise _reject("length_max", "is less than the sum of the necessary characters")
    return {field: policy[field] for field in DEFAULT_RAUTHY_PASSWORD_POLICY}


def load_recorded_rauthy_password_policy(data_dir: Path | str) -> dict[str, int | None] | None:
    """The password policy that Claire last gave to Rauthy, or None when this server has no record. Rauthy 0.37.2 gives 401 to `GET /auth/v1/password_policy` with an API key, thus the record of Claire is the source for the console and for each later apply."""
    path = _password_policy_path(data_dir)
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return normalize_rauthy_password_policy(loaded.get("policy") if isinstance(loaded, dict) else None)
    except (OSError, ValueError, RauthyOpsError) as exc:
        log.warning("The recorded Rauthy password policy at %s is not usable (%s). Save the policy again on /admin/idp.", path, type(exc).__name__)
        return None


def generate_compliant_password(*, username: str | None = None, length: int = 24, policy: Mapping[str, int | None] | None = None) -> str:
    """Generate a random ASCII password compliant with `auth_db.check_password_policy` and with `policy` (default: `DEFAULT_RAUTHY_PASSWORD_POLICY`). The length is `length`, moved into the length range of the policy."""
    effective_policy = dict(policy) if policy is not None else DEFAULT_RAUTHY_PASSWORD_POLICY
    counts = [max(1, int(effective_policy.get(field) or 0)) for field in _PASSWORD_POLICY_CLASS_FIELDS]
    length_min = max(auth_db.MIN_PASSWORD_LENGTH, int(effective_policy.get("length_min") or 0))
    effective_len = max(length_min, int(length), sum(counts))
    if effective_policy.get("length_max"):
        effective_len = min(effective_len, int(effective_policy["length_max"] or effective_len))
    alphabet = string.ascii_letters + string.digits + _SAFE_PASSWORD_SYMBOLS
    rng = secrets.SystemRandom()
    while True:
        chars = [
            *[secrets.choice(string.ascii_lowercase) for _ in range(counts[0])],
            *[secrets.choice(string.ascii_uppercase) for _ in range(counts[1])],
            *[secrets.choice(string.digits) for _ in range(counts[2])],
            *[secrets.choice(_SAFE_PASSWORD_SYMBOLS) for _ in range(counts[3])],
            *[secrets.choice(alphabet) for _ in range(effective_len - sum(counts))],
        ]
        rng.shuffle(chars)
        candidate = "".join(chars)
        try:
            auth_db.check_password_policy(candidate, username=username)
        except auth_db.PasswordRejected:
            continue
        return candidate


def _resolve_brand_icon_bytes(filename: str) -> bytes | None:
    """Load a static brand PNG icon file when present under `bible/static/icons`."""
    icon_path = Path(__file__).resolve().parents[2] / "bible" / "static" / "icons" / filename
    if not icon_path.is_file():
        return None
    try:
        return icon_path.read_bytes()
    except OSError:
        return None


class _RauthyApiClient:
    """Thin Rauthy Admin API client supporting injectable `httpx`-compatible clients."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key_name: str,
        api_key_secret: str,
        http_client: Any = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = _normalize_rauthy_base_url(base_url)
        self.api_base = f"{self.base_url}/auth/v1"
        self._auth_header = f"API-Key {api_key_name}${api_key_secret}"
        self._external_client = http_client is not None
        self._client = http_client if http_client is not None else httpx.Client(timeout=timeout, trust_env=False)

    def close(self) -> None:
        if not self._external_client and hasattr(self._client, "close"):
            self._client.close()

    def __enter__(self) -> _RauthyApiClient:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _raw_request(self, method: str, url: str, *, headers: Mapping[str, str] | None = None, json_body: Any | None = None, files: Any | None = None) -> tuple[int, Any]:
        req_headers = {"Accept": "application/json", **(dict(headers) if headers else {})}
        try:
            if hasattr(self._client, "request"):
                kwargs: dict[str, Any] = {"headers": req_headers}
                if files is not None:
                    kwargs["files"] = files
                elif json_body is not None:
                    kwargs["json"] = json_body
                resp = self._client.request(method, url, **kwargs)
            else:
                fn = getattr(self._client, method.lower())
                kwargs = {"headers": req_headers}
                if files is not None:
                    kwargs["files"] = files
                elif json_body is not None:
                    kwargs["json"] = json_body
                resp = fn(url, **kwargs)
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise RauthyOpsError(f"Rauthy request failed ({method} {url}): {exc}", status_code=503, code="rauthy_unavailable") from exc

        status_code = int(resp.status_code)
        text = resp.text if isinstance(getattr(resp, "text", None), str) else ""
        if not text.strip():
            return status_code, None
        try:
            return status_code, resp.json()
        except ValueError:
            return status_code, text

    def wait_for_discovery(self, *, wait_seconds: int = 45) -> str:
        discovery_url = f"{self.api_base}/.well-known/openid-configuration"
        deadline = time.monotonic() + max(0, int(wait_seconds))
        last_error = "no discovery response"
        while True:
            try:
                status, payload = self._raw_request("GET", discovery_url)
                if status == 200 and isinstance(payload, Mapping) and payload.get("issuer"):
                    return str(payload["issuer"])
                last_error = f"HTTP {status}"
            except RauthyOpsError as exc:
                last_error = str(exc)
            if time.monotonic() >= deadline:
                raise RauthyOpsError(f"Rauthy discovery did not become ready at {discovery_url}: {last_error}", status_code=503, code="rauthy_unavailable")
            time.sleep(0.5)

    def api(self, method: str, path: str, json_body: Any | None = None, *, files: Any | None = None) -> tuple[int, Any]:
        return self._raw_request(method, f"{self.api_base}{path}", headers={"Authorization": self._auth_header}, json_body=json_body, files=files)

    def must_api(self, method: str, path: str, json_body: Any | None = None, *, files: Any | None = None) -> Any:
        status, body = self.api(method, path, json_body=json_body, files=files)
        if status == 404 and path.startswith("/users/"):
            raise RauthyOpsError(f"Rauthy user not found ({path}): {body}", status_code=404, code="user_not_found")
        if status >= 500:
            raise RauthyOpsError(f"Rauthy API {method} {path} failed with HTTP {status}: {body}", status_code=status, code="rauthy_unavailable")
        if status >= 400:
            raise RauthyOpsError(f"Rauthy API {method} {path} failed with HTTP {status}: {body}", status_code=status, code="rauthy_error")
        return body


def _resolve_ops_credentials(data_dir: Path, *, api_key_name: str | None = None, api_key_secret: str | None = None) -> tuple[str, str]:
    meta = _load_bootstrap_meta(data_dir)
    key_name = (api_key_name or str(meta.get("api_key_name") or "")).strip()
    key_secret = (api_key_secret or str(meta.get("api_key_secret") or "")).strip()
    if not key_name or not key_secret:
        raise RauthyOpsError(f"Rauthy ops credentials not found in {_bootstrap_meta_path(data_dir)}", status_code=503, code="rauthy_unavailable")
    return key_name, key_secret


# The fields of ``UserValuesRequest`` of the Rauthy 0.37.2 user API (its OpenAPI document). ``tz`` is the IANA time zone of the user.
_RAUTHY_USER_VALUE_FIELDS: tuple[str, ...] = ("birthdate", "city", "country", "phone", "street", "tz", "zip")


def _user_put_payload(
    existing_user: Mapping[str, Any] | None,
    *,
    email: str,
    password: str | None = None,
    groups_to_ensure: tuple[str, ...] = (),
    roles_to_ensure: tuple[str, ...] = (),
    roles_to_remove: tuple[str, ...] = (),
    default_given_name: str = "Claire",
    default_family_name: str = "User",
) -> dict[str, Any]:
    src = existing_user or {}
    groups = [str(g) for g in (src.get("groups") or []) if g]
    for group in groups_to_ensure:
        if group and group not in groups:
            groups.append(group)
    if not groups:
        groups = ["user"]
    remove_set = {r for r in roles_to_remove if r}
    roles = [str(r) for r in (src.get("roles") or []) if r and str(r) not in remove_set]
    for role in roles_to_ensure:
        if role and role not in roles:
            roles.append(role)
    if not roles:
        roles = ["user"]
    given_name = src.get("given_name")
    family_name = src.get("family_name")
    payload: dict[str, Any] = {
        "email": email,
        "given_name": str(given_name) if given_name is not None else default_given_name,
        "family_name": str(family_name) if family_name is not None else default_family_name,
        "language": str(src.get("language") or "en"),
        "roles": roles,
        "groups": groups,
        "enabled": bool(src.get("enabled", True)),
        "email_verified": True,
    }
    if password is not None:
        payload["password"] = password
    # ``PUT /users/{id}`` replaces the whole ``user_values`` object (measured on Rauthy 0.37.2): a PUT without it removes the time zone and the address values. Thus the PUT carries the stored values; ``preferred_username`` is not a field of ``UserValuesRequest`` and has its own path.
    src_values = src.get("user_values")
    values = {key: src_values[key] for key in _RAUTHY_USER_VALUE_FIELDS if src_values.get(key) not in (None, "")} if isinstance(src_values, Mapping) else {}
    if values:
        payload["user_values"] = values
    return payload


def _upsert_rauthy_user(
    client: _RauthyApiClient,
    *,
    existing_user: dict[str, Any] | None,
    email: str,
    password: str | None,
    groups_to_ensure: tuple[str, ...] = (),
    roles_to_ensure: tuple[str, ...] = (),
    roles_to_remove: tuple[str, ...] = (),
    default_given_name: str = "Claire",
    default_family_name: str = "User",
) -> dict[str, Any]:
    if existing_user is None:
        create_groups = list(dict.fromkeys(["user", *groups_to_ensure]))
        create_roles = list(dict.fromkeys([r for r in ("user", *roles_to_ensure) if r and r not in roles_to_remove])) or ["user"]
        create_status, create_body = client.api(
            "POST",
            "/users",
            {
                "email": email,
                "given_name": default_given_name,
                "family_name": default_family_name,
                "language": "en",
                "roles": create_roles,
                "groups": create_groups,
            },
        )
        if create_status in (400, 409):
            raise RauthyOpsError(f"Email {email!r} is already in use in Rauthy: {create_body}", status_code=409, code="email_already_in_use")
        if create_status >= 500:
            raise RauthyOpsError(f"Rauthy POST /users failed with HTTP {create_status}: {create_body}", status_code=create_status, code="rauthy_unavailable")
        if create_status >= 400 or not isinstance(create_body, Mapping) or not create_body.get("id"):
            raise RauthyOpsError(f"Rauthy POST /users failed with HTTP {create_status}: {create_body}", status_code=create_status, code="rauthy_error")
        existing_user = dict(create_body)

    user_id = str(existing_user["id"])
    # Rauthy's GET /users list returns UserResponseSimple without roles or groups; fetch full user details before PUT.
    if "roles" not in existing_user or "groups" not in existing_user:
        full_user = client.must_api("GET", f"/users/{user_id}")
        if isinstance(full_user, Mapping):
            existing_user = {**existing_user, **dict(full_user), "id": user_id}

    put_payload = _user_put_payload(
        existing_user,
        email=email,
        password=password,
        groups_to_ensure=groups_to_ensure,
        roles_to_ensure=roles_to_ensure,
        roles_to_remove=roles_to_remove,
        default_given_name=default_given_name,
        default_family_name=default_family_name,
    )
    put_status, put_body = client.api("PUT", f"/users/{user_id}", put_payload)
    if put_status == 400 and password is not None and "email" not in str(put_body).lower():
        raise RauthyOpsError(f"Rauthy rejected password: {put_body}", status_code=400, code="password_rejected")
    if put_status in (400, 409):
        raise RauthyOpsError(f"Email {email!r} is already in use in Rauthy: {put_body}", status_code=409, code="email_already_in_use")
    if put_status == 404:
        raise RauthyOpsError(f"Rauthy user {user_id!r} not found", status_code=404, code="user_not_found")
    if put_status >= 500:
        raise RauthyOpsError(f"Rauthy PUT /users/{user_id} failed with HTTP {put_status}: {put_body}", status_code=put_status, code="rauthy_unavailable")
    if put_status >= 400:
        raise RauthyOpsError(f"Rauthy PUT /users/{user_id} failed with HTTP {put_status}: {put_body}", status_code=put_status, code="rauthy_error")
    if isinstance(put_body, Mapping):
        merged = dict(put_body)
        merged.setdefault("id", user_id)
        return merged
    return {**existing_user, **put_payload, "id": user_id}


def _find_admin_candidate_user(users: list[dict[str, Any]], *, target_email: str | None, meta_admin_email: str | None) -> dict[str, Any] | None:
    for candidate in (target_email, BOOTSTRAP_PENDING_EMAIL, meta_admin_email, "admin@localhost"):
        if not candidate:
            continue
        needle = candidate.strip().lower()
        found = next((u for u in users if str(u.get("email") or "").strip().lower() == needle), None)
        if found is not None:
            return found
    return None


def _apply_rauthy_password_policy(client: _RauthyApiClient, *, data_dir: Path | str, policy: Mapping[str, Any] | None = None) -> dict[str, int | None]:
    """Give a password policy to Rauthy and record it. `policy` None: the recorded policy of this server, or `DEFAULT_RAUTHY_PASSWORD_POLICY` when the server has no record (first deployment). Thus a later bootstrap or sync does not replace the policy of the server administrator."""
    if policy is not None:
        target = normalize_rauthy_password_policy(policy)
    else:
        target = load_recorded_rauthy_password_policy(data_dir) or dict(DEFAULT_RAUTHY_PASSWORD_POLICY)
    client.must_api("PUT", "/password_policy", target)
    _atomic_write_private(_password_policy_path(data_dir), json.dumps({"policy": target, "updated_at": time.time()}, indent=2) + "\n")
    return target


def rauthy_password_policy_state(data_dir: Path | str) -> dict[str, Any]:
    """The password policy state for `/admin/idp`: the recorded policy (None when the server has no record), the first-deployment default, and the permitted ranges."""
    return {
        "policy": load_recorded_rauthy_password_policy(data_dir),
        "default": dict(DEFAULT_RAUTHY_PASSWORD_POLICY),
        "ranges": {field: list(bounds) for field, bounds in {**RAUTHY_PASSWORD_POLICY_REQUIRED_RANGES, **RAUTHY_PASSWORD_POLICY_OPTIONAL_RANGES}.items()},
    }


def set_rauthy_password_policy(
    *,
    data_dir: Path,
    policy: Any,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> dict[str, int | None]:
    """Check `policy`, give it to Rauthy with `PUT /auth/v1/password_policy`, and record it. Rauthy applies the policy to each new password; it does not check the stored passwords again."""
    target = normalize_rauthy_password_policy(policy)
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        raise RauthyOpsError("Rauthy ops credentials are not configured.", status_code=503, code="rauthy_unavailable")
    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")
    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        return _apply_rauthy_password_policy(client, data_dir=data_dir, policy=target)


def _apply_rauthy_branding(client: _RauthyApiClient, *, client_ids: tuple[str, ...]) -> dict[str, Any]:
    """Apply Claire's light/dark theme, logo, and favicon across target Rauthy clients."""
    unique_ids = tuple(dict.fromkeys(cid.strip() for cid in client_ids if cid and cid.strip()))
    logo_bytes = _resolve_brand_icon_bytes("android-chrome-192x192.png")
    favicon_bytes = _resolve_brand_icon_bytes("favicon-48x48.png") or _resolve_brand_icon_bytes("favicon-32x32.png")
    themed_clients: list[str] = []
    logo_clients: list[str] = []
    favicon_clients: list[str] = []
    for cid in unique_ids:
        client.must_api("PUT", f"/theme/{cid}", {"client_id": cid, **CLAIRE_RAUTHY_THEME})
        themed_clients.append(cid)
        if logo_bytes is not None:
            client.must_api("PUT", f"/clients/{cid}/logo", files={"file": ("claire-logo.png", logo_bytes, "image/png")})
            logo_clients.append(cid)
        if favicon_bytes is not None:
            fav_status, fav_body = client.api("PUT", f"/clients/{cid}/favicon", files={"file": ("claire-favicon.png", favicon_bytes, "image/png")})
            if fav_status in (401, 403) or fav_status >= 500:
                code = "rauthy_unavailable" if fav_status >= 500 else "rauthy_error"
                raise RauthyOpsError(f"Rauthy API PUT /clients/{cid}/favicon failed with HTTP {fav_status}: {fav_body}", status_code=fav_status, code=code)
            if fav_status < 400:
                favicon_clients.append(cid)
            elif fav_status not in (404, 405):
                raise RauthyOpsError(f"Rauthy API PUT /clients/{cid}/favicon failed with HTTP {fav_status}: {fav_body}", status_code=fav_status, code="rauthy_error")
    return {
        "themed_clients": themed_clients,
        "logo_clients": logo_clients,
        "favicon_clients": favicon_clients,
    }


def _ensure_rauthy_scopes_group_and_client(
    client: _RauthyApiClient,
    *,
    public_url: str,
    provider_id: str,
    client_id: str,
    admin_group: str,
    rotate_secret: bool,
    data_dir: Path | str,
) -> str:
    scopes_raw = client.must_api("GET", "/scopes")
    existing_scopes = {str(item.get("name") or "") for item in scopes_raw if isinstance(item, Mapping)} if isinstance(scopes_raw, list) else set()
    for required_scope in REQUIRED_RAUTHY_SCOPES:
        if required_scope not in existing_scopes:
            client.must_api("POST", "/scopes", {"scope": required_scope})

    groups_raw = client.must_api("GET", "/groups")
    existing_groups = {str(item.get("name") or "") for item in groups_raw if isinstance(item, Mapping)} if isinstance(groups_raw, list) else set()
    if admin_group not in existing_groups:
        client.must_api("POST", "/groups", {"group": admin_group})

    clean_public = public_url.strip().rstrip("/")
    callback_uri = f"{clean_public}/auth/oidc/{provider_id}/callback"
    bcl_uri = f"{clean_public}/auth/oidc/{provider_id}/backchannel-logout"
    post_logout_uri = f"{clean_public}/login"

    clients_raw = client.must_api("GET", "/clients")
    clients_list = clients_raw if isinstance(clients_raw, list) else []
    if not any(isinstance(c, Mapping) and str(c.get("id") or "") == client_id for c in clients_list):
        client.must_api(
            "POST",
            "/clients",
            {
                "id": client_id,
                "name": "Claire Bible",
                "confidential": True,
                "redirect_uris": [callback_uri],
                "post_logout_redirect_uris": [post_logout_uri],
            },
        )

    client.must_api(
        "PUT",
        f"/clients/{client_id}",
        {
            "name": "Claire Bible",
            "client_uri": clean_public,
            "confidential": True,
            "redirect_uris": [callback_uri],
            "post_logout_redirect_uris": [post_logout_uri],
            "allowed_origins": [clean_public],
            "enabled": True,
            "flows_enabled": ["authorization_code", "refresh_token"],
            "access_token_alg": "RS256",
            "id_token_alg": "RS256",
            "auth_code_lifetime": 60,
            "access_token_lifetime": 900,
            "scopes": list(CLIENT_ALLOWED_SCOPES),
            "default_scopes": list(CLIENT_DEFAULT_SCOPES),
            "challenges": ["S256"],
            "force_mfa": False,
            "backchannel_logout_uri": bcl_uri,
            "claims_at_root": True,
        },
    )

    _apply_rauthy_password_policy(client, data_dir=data_dir)
    _apply_rauthy_branding(client, client_ids=("rauthy", client_id))

    client_secret = ""
    if not rotate_secret:
        sec_status, sec_body = client.api("GET", f"/clients/{client_id}/secret")
        if sec_status == 200 and isinstance(sec_body, Mapping):
            client_secret = str(sec_body.get("secret") or "")
    if not client_secret:
        rotated = client.must_api("PUT", f"/clients/{client_id}/secret")
        if not isinstance(rotated, Mapping) or not rotated.get("secret"):
            raise RauthyOpsError("Rauthy did not return a client secret.", code="rauthy_error")
        client_secret = str(rotated["secret"])
    return client_secret


def _save_idp_config_and_secret(
    auth_conn: sqlite3.Connection,
    *,
    data_dir: Path,
    provider_id: str,
    client_id: str,
    display_name: str,
    issuer: str,
    client_secret: str,
) -> None:
    secret_svc = get_secret_service(data_dir / "auth" / "master.key", reload=True)
    auth_db.set_idp_client_secret(auth_conn, provider_id, client_secret, secret_service=secret_svc)
    existing_providers = [item for item in auth_db.load_idp_providers(data_dir) if item.id != provider_id]
    provider_meta = auth_db.IdpProviderMeta(
        id=provider_id,
        type="oidc",
        display_name=display_name,
        client_id=client_id,
        enabled=True,
        allow_signup=True,
        issuer=issuer,
        scopes=CLIENT_ALLOWED_SCOPES,
        reauth_max_age=0,
        reauth_session="same",
    )
    auth_db.save_idp_providers(data_dir, [*existing_providers, provider_meta])


def _ensure_identity_linked(
    auth_conn: sqlite3.Connection,
    *,
    issuer: str,
    sub: str,
    account_id: int,
    provider_id: str,
) -> None:
    existing = auth_db.find_account_identity(auth_conn, iss=issuer, sub=sub)
    if existing is not None:
        if existing.account_id != account_id:
            raise RauthyOpsError(f"Rauthy identity ({issuer}, {sub}) is already linked to account {existing.account_id}", status_code=409, code="email_already_in_use")
        return
    auth_db.link_account_identity(auth_conn, iss=issuer, sub=sub, account_id=account_id, provider_id=provider_id, created_account=False)


def _has_provider_identity(identities: list[auth_db.AccountIdentityRecord], *, provider_id: str, issuer: str | None = None) -> bool:
    issuer_norm = auth_db.issuer_key(issuer) if issuer else ""
    for ident in identities:
        if ident.provider_id == provider_id:
            return True
        if issuer_norm and auth_db.issuer_key(ident.iss) == issuer_norm:
            return True
    return False


def sync_account_email_to_rauthy(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    new_email: str,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> bool:
    """Sync a linked account's email to Rauthy via GET + PUT `/auth/v1/users/{sub}` before `auth.db` writes."""
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    if not identities:
        return False

    sub = identities[0].sub
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        raise RauthyOpsError("Rauthy ops credentials are not configured.", status_code=503, code="rauthy_unavailable")

    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")

    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        current_user = client.must_api("GET", f"/users/{sub}")
        if not isinstance(current_user, Mapping):
            raise RauthyOpsError(f"Unexpected Rauthy user payload for {sub!r}", status_code=502, code="rauthy_error")
        _upsert_rauthy_user(
            client,
            existing_user={**dict(current_user), "id": str(current_user.get("id") or sub)},
            email=new_email,
            password=None,
        )
    return True


def sync_account_time_zone_to_rauthy(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    time_zone: str | None,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> bool:
    """Send the time zone of the account (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7) to Rauthy as ``user_values.tz`` through ``GET`` then ``PUT /auth/v1/users/{sub}``. ``None`` removes the value: Rauthy then uses its ``tz_fallback``. Claire is the source: the PUT replaces a value that the person set on the Rauthy account page. Returns False when the account has no Rauthy identity or no ops credentials are configured; raises ``RauthyOpsError`` when Rauthy fails."""
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    if not identities:
        return False
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        return False
    sub = identities[0].sub
    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")
    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        current_user = client.must_api("GET", f"/users/{sub}")
        if not isinstance(current_user, Mapping):
            raise RauthyOpsError(f"Unexpected Rauthy user payload for {sub!r}", status_code=502, code="rauthy_error")
        existing_email = str(current_user.get("email") or "").strip()
        if not existing_email:
            raise RauthyOpsError(f"Rauthy user {sub!r} has no email address.", status_code=502, code="rauthy_error")
        values = {k: v for k, v in dict(current_user.get("user_values") or {}).items() if k != "tz"}
        if time_zone is not None:
            values["tz"] = time_zone
        _upsert_rauthy_user(
            client,
            existing_user={**dict(current_user), "id": str(current_user.get("id") or sub), "user_values": values},
            email=existing_email,
            password=None,
        )
    return True


def send_account_time_zone_in_background(
    *,
    auth_db_file: Path,
    data_dir: Path,
    account_id: int,
    time_zone: str | None,
    rauthy_internal_url: str | None = None,
) -> threading.Thread | None:
    """Run ``sync_account_time_zone_to_rauthy`` in a daemon thread, thus a request or a sign-in does not wait for Rauthy. A failure writes one warning and changes nothing in Claire: the next change of the zone or the next sign-in sends it again. Returns None (no thread) when this server has no Rauthy ops credentials."""
    if load_rauthy_ops_credentials(Path(data_dir)) is None:
        return None

    def _run() -> None:
        try:
            conn = sqlite3.connect(Path(auth_db_file).resolve().as_uri() + "?mode=rw", uri=True, timeout=30.0)
            conn.row_factory = sqlite3.Row
            try:
                sync_account_time_zone_to_rauthy(data_dir=Path(data_dir), auth_conn=conn, account_id=account_id, time_zone=time_zone, rauthy_internal_url=rauthy_internal_url)
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - a failure of the send must not stop the caller (design Section 3.7)
            log.warning("account %s: Claire did not send the time zone to Rauthy (it sends it again at the next change or sign-in): %s", account_id, exc)

    thread = threading.Thread(target=_run, name=f"rauthy-time-zone-{account_id}", daemon=True)
    thread.start()
    return thread


def has_rauthy_account_management(data_dir: Path | None, auth_conn: sqlite3.Connection, account_id: int) -> bool:
    """Return True when `account_id` is linked to Rauthy and this server holds Rauthy ops credentials."""
    if data_dir is None or load_rauthy_ops_credentials(Path(data_dir)) is None:
        return False
    return any(i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID for i in auth_db.list_account_identities(auth_conn, account_id=account_id))


def sync_account_password_to_rauthy(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    new_password: str,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> bool:
    """Sync a linked account's password to Rauthy via GET + PUT `/auth/v1/users/{sub}`."""
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    if not identities:
        return False

    sub = identities[0].sub
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        raise RauthyOpsError("Rauthy ops credentials are not configured.", status_code=503, code="rauthy_unavailable")

    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")

    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        current_user = client.must_api("GET", f"/users/{sub}")
        if not isinstance(current_user, Mapping):
            raise RauthyOpsError(f"Unexpected Rauthy user payload for {sub!r}", status_code=502, code="rauthy_error")
        existing_email = str(current_user.get("email") or "").strip()
        if not existing_email:
            raise RauthyOpsError(f"Rauthy user {sub!r} has no email address.", status_code=502, code="rauthy_error")
        _upsert_rauthy_user(
            client,
            existing_user={**dict(current_user), "id": str(current_user.get("id") or sub)},
            email=existing_email,
            password=new_password,
        )
    return True


def bootstrap_fresh_admin(
    *,
    data_dir: Path,
    db_file: Path,
    rauthy_url: str = DEFAULT_RAUTHY_INTERNAL_URL,
    public_url: str,
    admin_username: str | None = None,
    admin_email: str,
    admin_display_name: str | None = None,
    admin_password: str | None = None,
    provider_id: str = DEFAULT_RAUTHY_PROVIDER_ID,
    client_id: str = DEFAULT_RAUTHY_CLIENT_ID,
    display_name: str = "Rauthy",
    admin_group: str = DEFAULT_ADMIN_GROUP,
    wait_seconds: int = 45,
    rotate_secret: bool = False,
    scrub_secrets: bool = False,
    server_reserved: frozenset[str] = frozenset(),
    api_key_name: str | None = None,
    api_key_secret: str | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Provision Rauthy OIDC resources + admin user, complete `/setup` for `ADMIN_ACCOUNT_ID=1`, and store email/identity."""
    clean_public_url = public_url.strip().rstrip("/")
    if not clean_public_url:
        raise ValueError("Claire public URL is required (--public-url).")
    clean_rauthy_url = _normalize_rauthy_base_url(rauthy_url)
    if not clean_rauthy_url:
        raise ValueError("Rauthy URL is required (--rauthy-url).")

    normalized_email = auth_db.normalize_and_validate_email(admin_email)
    meta = _load_bootstrap_meta(data_dir)
    key_name, key_secret = _resolve_ops_credentials(data_dir, api_key_name=api_key_name, api_key_secret=api_key_secret)

    db_conn = dbm.connect(db_file)
    dbm.init_db(db_conn)
    try:
        store = accounts_store.AccountStore(db_conn)
        admin_acct = store.get(accounts_store.ADMIN_ACCOUNT_ID)
        if admin_acct.status == "setup_required":
            raw_username = str(admin_username or "")
            validated_username = username_policy.validate_username(raw_username, server_reserved=server_reserved)
            if store.is_username_retired(validated_username):
                raise username_policy.UsernameRejected("retired")
            taken = store.find_by_username(validated_username)
            if taken is not None and taken.id != accounts_store.ADMIN_ACCOUNT_ID:
                raise username_policy.UsernameRejected("taken")
            effective_display_name = (admin_display_name or "").strip() or validated_username
        else:
            validated_username = admin_acct.username or (admin_username or "admin")
            effective_display_name = (admin_display_name or "").strip() or admin_acct.display_name or validated_username

        if admin_password is not None and admin_password != "":
            auth_db.check_password_policy(admin_password, username=validated_username)
            resolved_password = admin_password
        else:
            resolved_password = generate_compliant_password(username=validated_username)

        with _RauthyApiClient(base_url=clean_rauthy_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
            issuer = client.wait_for_discovery(wait_seconds=wait_seconds)
            client_secret = _ensure_rauthy_scopes_group_and_client(
                client,
                public_url=clean_public_url,
                provider_id=provider_id,
                client_id=client_id,
                admin_group=admin_group,
                rotate_secret=rotate_secret,
                data_dir=data_dir,
            )
            users_raw = client.must_api("GET", "/users")
            users = [dict(u) for u in users_raw if isinstance(u, Mapping)] if isinstance(users_raw, list) else []
            target_user = _find_admin_candidate_user(users, target_email=normalized_email, meta_admin_email=str(meta.get("admin_email") or ""))
            updated_user = _upsert_rauthy_user(
                client,
                existing_user=target_user,
                email=normalized_email,
                password=resolved_password,
                groups_to_ensure=(admin_group,),
                roles_to_remove=(RAUTHY_ADMIN_ROLE,),
                default_given_name=effective_display_name,
                default_family_name="Admin",
            )
            admin_sub = str(updated_user["id"])

        if admin_acct.status == "setup_required":
            store.complete_setup(accounts_store.ADMIN_ACCOUNT_ID, username=validated_username, display_name=effective_display_name)
    finally:
        db_conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        auth_db.set_account_email(auth_conn, accounts_store.ADMIN_ACCOUNT_ID, normalized_email, source="cli_setup", rauthy_synced=True)
        _ensure_identity_linked(auth_conn, issuer=issuer, sub=admin_sub, account_id=accounts_store.ADMIN_ACCOUNT_ID, provider_id=provider_id)
        _save_idp_config_and_secret(
            auth_conn,
            data_dir=data_dir,
            provider_id=provider_id,
            client_id=client_id,
            display_name=display_name,
            issuer=issuer,
            client_secret=client_secret,
        )
        auth_db.record_admin_audit(
            auth_conn,
            actor_account_id=accounts_store.ADMIN_ACCOUNT_ID,
            action="account.setup",
            target_account_id=accounts_store.ADMIN_ACCOUNT_ID,
            detail={"channel": "cli", "provider_id": provider_id, "rauthy_sub": admin_sub},
        )
    finally:
        auth_conn.close()

    if scrub_secrets:
        scrub_rauthy_plaintext_passwords(data_dir)

    return {
        "issuer": issuer,
        "provider_id": provider_id,
        "client_id": client_id,
        "admin_username": validated_username,
        "admin_email": normalized_email,
        "admin_password": resolved_password,
        "admin_sub": admin_sub,
        "status": "ok",
    }


def _pending_account_entry(acct: accounts_store.Account, *, missing_email: bool, missing_identity: bool) -> dict[str, Any]:
    return {
        "account_id": acct.id,
        "username": acct.username,
        "role": acct.role,
        "missing_email": missing_email,
        "missing_identity": missing_identity,
    }


def _derive_activitypub_handle_email(username: str | None, *, public_url: str) -> str | None:
    """Derive a default handle email (<username>@<host>) from an existing account username."""
    clean_user = str(username or "").strip().lower()
    if not clean_user:
        return None
    raw_url = public_url.strip()
    parsed = urlsplit(raw_url if "://" in raw_url else f"https://{raw_url}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host:
        try:
            return auth_db.normalize_and_validate_email(f"{clean_user}@{host}", allow_example_domains=True)
        except auth_db.EmailValidationError:
            pass
    try:
        return auth_db.normalize_and_validate_email(f"{clean_user}@{HANDLE_FALLBACK_DOMAIN}", allow_example_domains=True)
    except auth_db.EmailValidationError:
        return None


def _resolve_cutover_target_email(
    acct: accounts_store.Account,
    *,
    normalized_admin_email: str | None,
    normalized_map: Mapping[str, str],
    stored_rec: auth_db.AccountEmailRecord | None,
    public_url: str,
    auto_fill_handle_emails: bool,
) -> tuple[str | None, bool]:
    """Resolve the target email for cutover and report whether it came from an ActivityPub handle."""
    uname_key = (acct.username or "").lower()
    if acct.id == accounts_store.ADMIN_ACCOUNT_ID and normalized_admin_email:
        return normalized_admin_email, False
    if uname_key and uname_key in normalized_map:
        return normalized_map[uname_key], False
    if stored_rec is not None:
        return stored_rec.email, False
    if auto_fill_handle_emails:
        derived = _derive_activitypub_handle_email(acct.username, public_url=public_url)
        if derived is not None:
            return derived, True
    return None, False


def cutover_existing_server(
    *,
    data_dir: Path,
    db_file: Path,
    rauthy_url: str = DEFAULT_RAUTHY_INTERNAL_URL,
    public_url: str,
    admin_email: str | None = None,
    emails_by_username: Mapping[str, str] | None = None,
    auto_fill_handle_emails: bool = True,
    provider_id: str = DEFAULT_RAUTHY_PROVIDER_ID,
    client_id: str = DEFAULT_RAUTHY_CLIENT_ID,
    display_name: str = "Rauthy",
    admin_group: str = DEFAULT_ADMIN_GROUP,
    wait_seconds: int = 45,
    rotate_secret: bool = False,
    dry_run: bool = False,
    scrub_secrets: bool = False,
    api_key_name: str | None = None,
    api_key_secret: str | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Converge an existing password-era Claire server onto Rauthy OIDC with fail-closed readiness checks."""
    clean_public_url = public_url.strip().rstrip("/")
    if not clean_public_url:
        raise ValueError("Claire public URL is required (--public-url).")
    clean_rauthy_url = _normalize_rauthy_base_url(rauthy_url)
    if not clean_rauthy_url:
        raise ValueError("Rauthy URL is required (--rauthy-url).")

    normalized_admin_email = auth_db.normalize_and_validate_email(admin_email) if admin_email is not None and admin_email.strip() else None
    normalized_map: dict[str, str] = {}
    if emails_by_username:
        for raw_user, raw_mail in emails_by_username.items():
            clean_user = str(raw_user or "").strip().lower()
            if not clean_user:
                raise ValueError("Empty username in emails mapping")
            normalized_map[clean_user] = auth_db.normalize_and_validate_email(str(raw_mail))

    db_conn = dbm.connect(db_file)
    dbm.init_db(db_conn)
    try:
        active_accounts = [acct for acct in accounts_store.AccountStore(db_conn).list_accounts() if acct.status == "active"]
    finally:
        db_conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        existing_emails = auth_db.list_account_emails(auth_conn)
        identities_by_account = {acct.id: auth_db.list_account_identities(auth_conn, account_id=acct.id) for acct in active_accounts}

        if dry_run:
            pending_accounts: list[dict[str, Any]] = []
            would_provision: list[dict[str, Any]] = []
            for acct in active_accounts:
                stored_rec = existing_emails.get(acct.id)
                effective_email, derived_from_handle = _resolve_cutover_target_email(
                    acct,
                    normalized_admin_email=normalized_admin_email,
                    normalized_map=normalized_map,
                    stored_rec=stored_rec,
                    public_url=clean_public_url,
                    auto_fill_handle_emails=auto_fill_handle_emails,
                )
                has_identity = _has_provider_identity(identities_by_account[acct.id], provider_id=provider_id)
                if effective_email is None:
                    pending_accounts.append(_pending_account_entry(acct, missing_email=True, missing_identity=not has_identity))
                elif not has_identity:
                    would_provision.append({"account_id": acct.id, "username": acct.username, "email": effective_email, "derived_from_handle": derived_from_handle})
            return {
                "cutover_ready": len(pending_accounts) == 0,
                "dry_run": True,
                "pending_accounts": pending_accounts,
                "would_provision": would_provision,
                "issued_credentials": [],
            }

        meta = _load_bootstrap_meta(data_dir)
        key_name, key_secret = _resolve_ops_credentials(data_dir, api_key_name=api_key_name, api_key_secret=api_key_secret)
        issued_credentials: list[dict[str, Any]] = []

        with _RauthyApiClient(base_url=clean_rauthy_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
            issuer = client.wait_for_discovery(wait_seconds=wait_seconds)
            client_secret = _ensure_rauthy_scopes_group_and_client(
                client,
                public_url=clean_public_url,
                provider_id=provider_id,
                client_id=client_id,
                admin_group=admin_group,
                rotate_secret=rotate_secret,
                data_dir=data_dir,
            )
            _save_idp_config_and_secret(
                auth_conn,
                data_dir=data_dir,
                provider_id=provider_id,
                client_id=client_id,
                display_name=display_name,
                issuer=issuer,
                client_secret=client_secret,
            )

            users_raw = client.must_api("GET", "/users")
            users = [dict(u) for u in users_raw if isinstance(u, Mapping)] if isinstance(users_raw, list) else []

            for acct in active_accounts:
                uname_key = (acct.username or "").lower()
                stored_rec = existing_emails.get(acct.id)
                is_admin = acct.id == accounts_store.ADMIN_ACCOUNT_ID
                target_email, derived_from_handle = _resolve_cutover_target_email(
                    acct,
                    normalized_admin_email=normalized_admin_email,
                    normalized_map=normalized_map,
                    stored_rec=stored_rec,
                    public_url=clean_public_url,
                    auto_fill_handle_emails=auto_fill_handle_emails,
                )

                idents = identities_by_account[acct.id]
                has_identity = _has_provider_identity(idents, provider_id=provider_id, issuer=issuer)

                if has_identity:
                    explicit_email = (normalized_admin_email or (normalized_map.get(uname_key) if uname_key else None)) if is_admin else (normalized_map.get(uname_key) if uname_key else None)
                    sync_email = explicit_email if explicit_email else (target_email if stored_rec is None else None)
                    sync_is_derived = False if explicit_email else derived_from_handle
                    if sync_email and (stored_rec is None or stored_rec.email != sync_email):
                        synced = sync_account_email_to_rauthy(
                            data_dir=data_dir,
                            auth_conn=auth_conn,
                            account_id=acct.id,
                            new_email=sync_email,
                            rauthy_internal_url=clean_rauthy_url,
                            http_client=http_client,
                        )
                        auth_db.set_account_email(auth_conn, acct.id, sync_email, source="cutover", rauthy_synced=synced, allow_example_domains=sync_is_derived)
                    continue

                if target_email is None:
                    continue

                if is_admin:
                    candidate_user = _find_admin_candidate_user(users, target_email=target_email, meta_admin_email=str(meta.get("admin_email") or ""))
                else:
                    candidate_user = next((u for u in users if str(u.get("email") or "").strip().lower() == target_email), None)
                    if candidate_user is not None:
                        linked = auth_db.find_account_identity(auth_conn, iss=issuer, sub=str(candidate_user["id"]))
                        if linked is not None and linked.account_id != acct.id:
                            raise RauthyOpsError(f"Email {target_email!r} is already linked to account {linked.account_id}", status_code=409, code="email_already_in_use")

                new_password = generate_compliant_password(username=acct.username, policy=load_recorded_rauthy_password_policy(data_dir))
                groups_to_ensure = (admin_group,) if (is_admin or acct.role == "admin") else ("user",)
                updated_user = _upsert_rauthy_user(
                    client,
                    existing_user=candidate_user,
                    email=target_email,
                    password=new_password,
                    groups_to_ensure=groups_to_ensure,
                    roles_to_remove=(RAUTHY_ADMIN_ROLE,),
                    default_given_name=acct.display_name or acct.username or ("Claire" if is_admin else "User"),
                    default_family_name="Admin" if is_admin else "Member",
                )
                users = [u for u in users if str(u.get("id") or "") != str(updated_user["id"])]
                users.append(updated_user)

                auth_db.set_account_email(auth_conn, acct.id, target_email, source="cutover", rauthy_synced=True, allow_example_domains=derived_from_handle)
                _ensure_identity_linked(auth_conn, issuer=issuer, sub=str(updated_user["id"]), account_id=acct.id, provider_id=provider_id)
                issued_credentials.append({"username": acct.username, "email": target_email, "password": new_password})

        final_emails = auth_db.list_account_emails(auth_conn)
        pending_accounts = []
        for acct in active_accounts:
            has_email = acct.id in final_emails
            has_identity = _has_provider_identity(
                auth_db.list_account_identities(auth_conn, account_id=acct.id),
                provider_id=provider_id,
                issuer=issuer,
            )
            if not has_email or not has_identity:
                pending_accounts.append(_pending_account_entry(acct, missing_email=not has_email, missing_identity=not has_identity))

        if pending_accounts:
            return {
                "cutover_ready": False,
                "issuer": issuer,
                "pending_accounts": pending_accounts,
                "issued_credentials": issued_credentials,
            }

        if scrub_secrets:
            scrub_rauthy_plaintext_passwords(data_dir)

        auth_db.record_admin_audit(
            auth_conn,
            actor_account_id=accounts_store.ADMIN_ACCOUNT_ID,
            action="auth.cutover",
            detail={"provider_id": provider_id, "provisioned_count": len(issued_credentials)},
        )
        return {
            "cutover_ready": True,
            "issuer": issuer,
            "issued_credentials": issued_credentials,
        }
    finally:
        auth_conn.close()


def get_auth_cutover_status(
    *,
    data_dir: Path,
    db_file: Path,
    auth_oidc_only: bool = False,
    oauth_issuer: str = "",
) -> dict[str, Any]:
    """Inspect Claire setup, account email coverage, IdP identity links, and cutover readiness."""
    clean_issuer = str(oauth_issuer or "").strip()
    if not db_file.is_file():
        return {
            "setup_required": True,
            "active_accounts": 0,
            "missing_email_count": 0,
            "unlinked_count": 0,
            "missing_email_accounts": [],
            "unlinked_accounts": [],
            "auth_oidc_only": bool(auth_oidc_only),
            "oauth_issuer": clean_issuer,
            "cutover_pending": False,
        }

    db_conn = dbm.connect_existing(db_file, readonly=True)
    try:
        all_accounts = accounts_store.AccountStore(db_conn).list_accounts()
    finally:
        db_conn.close()

    admin_acct = next((acct for acct in all_accounts if acct.id == accounts_store.ADMIN_ACCOUNT_ID), None)
    setup_required = bool(admin_acct is not None and admin_acct.status == "setup_required")
    active = [acct for acct in all_accounts if acct.status == "active"]

    emails_by_id: dict[int, auth_db.AccountEmailRecord] = {}
    linked_ids: set[int] = set()
    adb_path = auth_db.auth_db_path(data_dir)
    if adb_path.is_file():
        auth_conn = auth_db.connect_auth_db(adb_path)
        try:
            emails_by_id = auth_db.list_account_emails(auth_conn)
            for acct in active:
                if auth_db.list_account_identities(auth_conn, account_id=acct.id):
                    linked_ids.add(acct.id)
        finally:
            auth_conn.close()

    missing_email_accounts = [
        {"account_id": acct.id, "username": acct.username, "role": acct.role}
        for acct in active
        if acct.id not in emails_by_id
    ]
    unlinked_accounts = [
        {"account_id": acct.id, "username": acct.username, "role": acct.role}
        for acct in active
        if acct.id not in linked_ids
    ]
    cutover_pending = bool(
        missing_email_accounts
        or unlinked_accounts
        or (len(active) > 0 and (not auth_oidc_only or not clean_issuer))
    )
    return {
        "setup_required": setup_required,
        "active_accounts": len(active),
        "missing_email_count": len(missing_email_accounts),
        "unlinked_count": len(unlinked_accounts),
        "missing_email_accounts": missing_email_accounts,
        "unlinked_accounts": unlinked_accounts,
        "auth_oidc_only": bool(auth_oidc_only),
        "oauth_issuer": clean_issuer,
        "cutover_pending": cutover_pending,
    }


def _upsert_dotenv_values(path: Path, updates: Mapping[str, str]) -> None:
    existing_lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    seen: set[str] = set()
    updated_lines: list[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            updated_lines.append(line)
            continue
        raw_key = stripped.split("=", 1)[0].strip()
        prefix = "export " if raw_key.startswith("export ") else ""
        clean_key = raw_key[len("export "):].strip() if prefix else raw_key
        if clean_key in updates:
            seen.add(clean_key)
            updated_lines.append(f"{prefix}{clean_key}={updates[clean_key]}\n")
        else:
            updated_lines.append(line)
    if updated_lines and not updated_lines[-1].endswith("\n"):
        updated_lines[-1] += "\n"
    for key, value in updates.items():
        if key not in seen:
            updated_lines.append(f"{key}={value}\n")
    _atomic_write_private(path, "".join(updated_lines))


def bootstrap_rauthy_oidc(
    *,
    data_dir: Path,
    rauthy_url: str,
    public_url: str,
    provider_id: str = DEFAULT_RAUTHY_PROVIDER_ID,
    client_id: str = DEFAULT_RAUTHY_CLIENT_ID,
    display_name: str = "Rauthy",
    admin_group: str = DEFAULT_ADMIN_GROUP,
    admin_email: str | None = None,
    api_key_name: str | None = None,
    api_key_secret: str | None = None,
    wait_seconds: int = 30,
    rotate_secret: bool = False,
    write_env: Path | None = None,
    src_root: Path | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Idempotently provision Rauthy scopes, admin group membership, OIDC client, and Claire IdP config."""
    del src_root
    meta = _load_bootstrap_meta(data_dir)
    resolved_rauthy_url = _normalize_rauthy_base_url(rauthy_url or str(meta.get("pub_url") or ""))
    resolved_public_url = public_url.strip().rstrip("/")
    if not resolved_rauthy_url:
        raise RauthyOpsError("Rauthy base URL is required (--rauthy-url or CB_RAUTHY=1 runtime config).", code="rauthy_unavailable")
    if not resolved_public_url:
        raise RauthyOpsError("Claire public URL is required (--public-url or CLAIRE_FQDN).", code="rauthy_error")

    key_name, key_secret = _resolve_ops_credentials(data_dir, api_key_name=api_key_name, api_key_secret=api_key_secret)
    resolved_admin_email = (admin_email or str(meta.get("admin_email") or "")).strip()

    with _RauthyApiClient(base_url=resolved_rauthy_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        issuer = client.wait_for_discovery(wait_seconds=wait_seconds)
        client_secret = _ensure_rauthy_scopes_group_and_client(
            client,
            public_url=resolved_public_url,
            provider_id=provider_id,
            client_id=client_id,
            admin_group=admin_group,
            rotate_secret=rotate_secret,
            data_dir=data_dir,
        )
        users_raw = client.must_api("GET", "/users")
        users = [dict(u) for u in users_raw if isinstance(u, Mapping)] if isinstance(users_raw, list) else []
        target_user = _find_admin_candidate_user(users, target_email=resolved_admin_email or None, meta_admin_email=None)
        if target_user is None:
            raise RauthyOpsError(f"Admin user {resolved_admin_email or 'admin@localhost'!r} was not found in Rauthy.", status_code=404, code="user_not_found")
        current_groups = [str(g) for g in (target_user.get("groups") or []) if g]
        if admin_group not in current_groups:
            target_user = _upsert_rauthy_user(
                client,
                existing_user=target_user,
                email=str(target_user.get("email") or resolved_admin_email),
                password=None,
                groups_to_ensure=(admin_group,),
                default_given_name="Claire",
                default_family_name="Admin",
            )

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    try:
        _save_idp_config_and_secret(
            auth_conn,
            data_dir=data_dir,
            provider_id=provider_id,
            client_id=client_id,
            display_name=display_name,
            issuer=issuer,
            client_secret=client_secret,
        )
    finally:
        auth_conn.close()

    if write_env is not None:
        _upsert_dotenv_values(
            write_env,
            {
                "CLAIRE_AUTH_OIDC_ONLY": "1",
                "CLAIRE_OAUTH_ISSUER": issuer,
                "CLAIRE_ADMIN_BOOTSTRAP_CLAIM": "groups",
                "CLAIRE_ADMIN_BOOTSTRAP_GROUP": admin_group,
            },
        )

    return {
        "issuer": issuer,
        "provider_id": provider_id,
        "client_id": client_id,
        "admin_group": admin_group,
        "admin_email": str(target_user.get("email") or ""),
        "env_file": str(write_env) if write_env is not None else None,
    }


def sync_rauthy_branding_and_policy(
    *,
    data_dir: Path,
    rauthy_url: str = DEFAULT_RAUTHY_INTERNAL_URL,
    client_id: str = DEFAULT_RAUTHY_CLIENT_ID,
    wait_seconds: int = 30,
    api_key_name: str | None = None,
    api_key_secret: str | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Idempotently apply Claire's native branding and the password policy of this server (recorded policy, or the first-deployment default when the server has no record) to a running Rauthy instance."""
    meta = _load_bootstrap_meta(data_dir)
    resolved_rauthy_url = _normalize_rauthy_base_url(rauthy_url or str(meta.get("pub_url") or ""))
    if not resolved_rauthy_url:
        raise RauthyOpsError("Rauthy base URL is required.", status_code=503, code="rauthy_unavailable")
    key_name, key_secret = _resolve_ops_credentials(data_dir, api_key_name=api_key_name, api_key_secret=api_key_secret)
    with _RauthyApiClient(base_url=resolved_rauthy_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        issuer = client.wait_for_discovery(wait_seconds=wait_seconds)
        policy = _apply_rauthy_password_policy(client, data_dir=data_dir)
        branding = _apply_rauthy_branding(client, client_ids=("rauthy", client_id))
    return {
        "status": "ok",
        "issuer": issuer,
        "client_id": client_id,
        "password_policy": policy,
        "branding": branding,
    }


def resolve_rauthy_public_base_url(
    data_dir: Path | None,
    *,
    oauth_issuer: str = "",
    environment: str = "production",
) -> str | None:
    """Resolve the sanitized public Rauthy origin URL (without `/auth/v1`), or None when unavailable."""
    candidate = ""
    if data_dir is not None:
        providers = auth_db.load_idp_providers(Path(data_dir), include_secrets=False)
        rauthy_entry = next((p for p in providers if p.id == DEFAULT_RAUTHY_PROVIDER_ID and p.type == "oidc" and p.enabled and p.issuer), None)
        if rauthy_entry is not None:
            candidate = _normalize_rauthy_base_url(rauthy_entry.issuer)
    if not candidate and oauth_issuer.strip():
        candidate = _normalize_rauthy_base_url(oauth_issuer)
    if not candidate and data_dir is not None:
        try:
            meta = _load_bootstrap_meta(Path(data_dir))
        except RauthyOpsError:
            meta = {}
        pub_url = str(meta.get("pub_url") or "").strip()
        if pub_url:
            if "://" not in pub_url:
                scheme = "http" if environment == "development" else "https"
                candidate = _normalize_rauthy_base_url(f"{scheme}://{pub_url}")
            else:
                candidate = _normalize_rauthy_base_url(pub_url)
    if not candidate or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in candidate):
        return None
    parsed = urlsplit(candidate)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return None
    return candidate


def _unavailable_rauthy_security(account_url: str | None, *, available: bool, status: str) -> dict[str, Any]:
    return {
        "available": available,
        "status": status,
        "account_url": account_url,
        "mfa_enabled": False,
        "webauthn_enabled": False,
        "email_verified": False,
        "passkey_count": 0,
        "passkeys": [],
    }


def get_rauthy_account_security_status(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    oauth_issuer: str = "",
    environment: str = "production",
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Return Rauthy MFA/Passkey status and registered passkeys for `account_id`, degrading cleanly if unreachable."""
    public_base = resolve_rauthy_public_base_url(data_dir, oauth_issuer=oauth_issuer, environment=environment)
    account_url = f"{public_base}/auth/v1/account" if public_base else None
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if not identities or creds is None:
        return _unavailable_rauthy_security(account_url, available=False, status="not_linked")

    sub = identities[0].sub
    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        return _unavailable_rauthy_security(account_url, available=True, status="unavailable")

    key_name, key_secret = creds
    try:
        with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
            user_raw = client.must_api("GET", f"/users/{sub}")
            if not isinstance(user_raw, Mapping):
                return _unavailable_rauthy_security(account_url, available=True, status="unavailable")
            pk_status, pk_body = client.api("GET", f"/users/{sub}/webauthn")
            if pk_status in (401, 403) or pk_status >= 500:
                return _unavailable_rauthy_security(account_url, available=True, status="unavailable")
    except RauthyOpsError:
        return _unavailable_rauthy_security(account_url, available=True, status="unavailable")

    passkeys: list[dict[str, Any]] = []
    if pk_status == 200 and isinstance(pk_body, list):
        for item in pk_body:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            registered_at = item.get("registered") if item.get("registered") is not None else item.get("registered_at")
            last_used_at = item.get("last_used") if item.get("last_used") is not None else item.get("last_used_at")
            passkeys.append(
                {
                    "name": name,
                    "registered_at": registered_at,
                    "last_used_at": last_used_at,
                    "user_verified": item.get("user_verified"),
                }
            )
    webauthn_enabled = bool(passkeys) if pk_status == 200 else bool(user_raw.get("webauthn_user_id") or user_raw.get("webauthn_enabled"))
    return {
        "available": True,
        "status": "ok",
        "account_url": account_url,
        "mfa_enabled": webauthn_enabled,
        "webauthn_enabled": webauthn_enabled,
        "email_verified": bool(user_raw.get("email_verified", False)),
        "passkey_count": len(passkeys),
        "passkeys": passkeys,
    }


def delete_rauthy_account_passkey(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    passkey_name: str,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> str:
    """Delete one registered Rauthy WebAuthn passkey for `account_id` and return the cleaned passkey name."""
    clean_name = passkey_name.strip()
    if not clean_name or len(clean_name) > 128 or "/" in clean_name or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean_name):
        raise RauthyOpsError("Invalid passkey name.", status_code=400, code="invalid_request")
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    if not identities:
        raise RauthyOpsError("Account is not linked to Rauthy.", status_code=409, code="identity_not_linked")
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        raise RauthyOpsError("Rauthy ops credentials are not configured.", status_code=503, code="rauthy_unavailable")

    sub = identities[0].sub
    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")

    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        status, body = client.api("DELETE", f"/users/{sub}/webauthn/{quote(clean_name, safe='')}")
        if status == 404:
            raise RauthyOpsError(f"Passkey {clean_name!r} not found.", status_code=404, code="passkey_not_found")
        if status >= 500:
            raise RauthyOpsError(f"Rauthy DELETE /users/{sub}/webauthn failed with HTTP {status}: {body}", status_code=status, code="rauthy_unavailable")
        if status >= 400:
            raise RauthyOpsError(f"Rauthy DELETE /users/{sub}/webauthn failed with HTTP {status}: {body}", status_code=status, code="rauthy_error")
    return clean_name


def set_rauthy_account_admin_role(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    account_id: int,
    grant: bool,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> dict[str, Any]:
    """Grant or revoke Rauthy's `rauthy_admin` role JIT for the Rauthy user linked to `account_id`."""
    identities = [i for i in auth_db.list_account_identities(auth_conn, account_id=account_id) if i.provider_id == DEFAULT_RAUTHY_PROVIDER_ID]
    if not identities:
        raise RauthyOpsError("Account is not linked to Rauthy.", status_code=409, code="identity_not_linked")
    creds = load_rauthy_ops_credentials(Path(data_dir))
    if creds is None:
        raise RauthyOpsError("Rauthy ops credentials are not configured.", status_code=503, code="rauthy_unavailable")

    sub = identities[0].sub
    base_url = _normalize_rauthy_base_url(rauthy_internal_url or os.environ.get("CLAIRE_RAUTHY_INTERNAL_URL") or DEFAULT_RAUTHY_INTERNAL_URL)
    if not base_url:
        raise RauthyOpsError("Rauthy internal URL is empty.", status_code=503, code="rauthy_unavailable")

    key_name, key_secret = creds
    with _RauthyApiClient(base_url=base_url, api_key_name=key_name, api_key_secret=key_secret, http_client=http_client) as client:
        current_user = client.must_api("GET", f"/users/{sub}")
        if not isinstance(current_user, Mapping):
            raise RauthyOpsError(f"Unexpected Rauthy user payload for {sub!r}", status_code=502, code="rauthy_error")
        existing_email = str(current_user.get("email") or "").strip()
        if not existing_email:
            raise RauthyOpsError(f"Rauthy user {sub!r} has no email address.", status_code=502, code="rauthy_error")
        current_roles = [str(r) for r in (current_user.get("roles") or []) if r]
        has_role = RAUTHY_ADMIN_ROLE in current_roles
        changed = (grant and not has_role) or (not grant and has_role)
        if changed:
            _upsert_rauthy_user(
                client,
                existing_user={**dict(current_user), "id": str(current_user.get("id") or sub)},
                email=existing_email,
                password=None,
                roles_to_ensure=(RAUTHY_ADMIN_ROLE,) if grant else (),
                roles_to_remove=() if grant else (RAUTHY_ADMIN_ROLE,),
            )
    return {"user_id": sub, "rauthy_admin": grant, "changed": changed}


def reconcile_expired_rauthy_admin_roles(
    *,
    data_dir: Path,
    auth_conn: sqlite3.Connection,
    now: float | None = None,
    rauthy_internal_url: str | None = None,
    http_client: Any = None,
) -> int:
    """Revoke JIT `rauthy_admin` roles for any expired or revoked Rauthy admin gates."""
    current_ts = time.time() if now is None else now
    pending = auth_db.list_gates_pending_role_revocation(auth_conn, now=current_ts)
    if not pending:
        return 0
    reconciled = 0
    seen_accounts: set[int] = set()
    for gate in pending:
        if gate.account_id in seen_accounts:
            continue
        seen_accounts.add(gate.account_id)
        if auth_db.has_active_rauthy_admin_gate_for_account(auth_conn, gate.account_id, now=current_ts):
            continue
        try:
            set_rauthy_account_admin_role(
                data_dir=data_dir,
                auth_conn=auth_conn,
                account_id=gate.account_id,
                grant=False,
                rauthy_internal_url=rauthy_internal_url,
                http_client=http_client,
            )
        except RauthyOpsError as exc:
            if exc.code not in ("identity_not_linked", "user_not_found"):
                continue
        auth_db.mark_rauthy_admin_gate_role_revoked(auth_conn, account_id=gate.account_id, now=current_ts)
        reconciled += 1
    return reconciled
