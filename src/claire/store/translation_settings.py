"""Translation service settings of the server (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, item TR1).

- The settings are one JSON value in ``claire.db`` ``server_settings`` (key ``translation``): the selected service, the address of a LibreTranslate server, the region of an Azure resource, the daily limit of an account, and the API key. The key is encrypted with ``SecretService`` and the additional authenticated data ``translation:api_key``. No function of this module gives the key to a caller, except ``active_config`` (for the request of this process to the service).
- The result of the last test is one more ``server_settings`` value (key ``translation_test``). The console shows it.
- A change applies at once: each request reads the settings. No process keeps them.

Only this module reads and writes these ``server_settings`` keys (store boundary, DATA_STORE_LAYOUT_DESIGN.md Section 3 rule 6).
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Final

from .secrets import SecretError, SecretService, get_secret_service

SETTING_KEY: Final = "translation"
TEST_RESULT_KEY: Final = "translation_test"
SECRET_AAD: Final = "translation:api_key"
# ``none``: the server has no translation. The other names are the services of ``translation.providers.PROVIDERS``.
NO_PROVIDER: Final = "none"
PROVIDER_CHOICES: Final[tuple[str, ...]] = (NO_PROVIDER, "deepl", "google", "azure", "libretranslate")
# The services that need an API key. A LibreTranslate server needs one only when its operator set that.
KEY_REQUIRED: Final[frozenset[str]] = frozenset({"deepl", "google", "azure"})
# The characters that one account can send to the service on one UTC day, when the administrator stored no other number. 0 means no limit.
DEFAULT_DAILY_CHARACTERS: Final = 100_000
MAX_DAILY_CHARACTERS: Final = 100_000_000
_TEXT_MAX: Final[dict[str, int]] = {"endpoint": 2048, "region": 64, "api_key": 1024}


class TranslationSettingsError(ValueError):
    """A translation setting is not valid. ``field`` is the name of the setting."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def _read_json(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    try:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        value = json.loads(str(row[0]))
    except ValueError as exc:
        raise RuntimeError(f"server_settings.{key} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"server_settings.{key} has an unexpected shape")
    return value


def _write_json(conn: sqlite3.Connection, key: str, value: dict[str, Any], *, updated_by: int | None, now: float | None = None) -> None:
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, json.dumps(value, sort_keys=True), time.time() if now is None else now, updated_by),
    )
    conn.commit()


def _stored(conn: sqlite3.Connection) -> dict[str, Any]:
    stored = _read_json(conn, SETTING_KEY) or {}
    daily = stored.get("daily_characters")
    return {
        "provider": stored.get("provider") if stored.get("provider") in PROVIDER_CHOICES else NO_PROVIDER,
        "endpoint": str(stored.get("endpoint") or ""),
        "region": str(stored.get("region") or ""),
        "daily_characters": int(daily) if isinstance(daily, int) and not isinstance(daily, bool) and 0 <= daily <= MAX_DAILY_CHARACTERS else DEFAULT_DAILY_CHARACTERS,
        "secret": stored.get("secret") if isinstance(stored.get("secret"), dict) else None,
    }


def _decrypt_secret(stored: dict[str, Any], secret_service: SecretService | None) -> str:
    enc = stored.get("secret")
    if not enc:
        return ""
    service = secret_service or get_secret_service()
    return service.decrypt(bytes.fromhex(str(enc["ciphertext"])), bytes.fromhex(str(enc["nonce"])), SECRET_AAD, int(enc.get("key_version", 1))).decode("utf-8")


def validate_update(body: Any) -> dict[str, Any]:
    """Check a partial update of the settings. Unknown keys and wrong values raise ``TranslationSettingsError``. An empty string clears ``endpoint`` or ``region``; the API key is cleared only by the key ``clear_api_key``."""
    from ..translation.providers import check_endpoint

    if not isinstance(body, dict) or not body:
        raise TranslationSettingsError("body", "the body must be a JSON object with one setting or more")
    checked: dict[str, Any] = {}
    for key, value in body.items():
        if key == "provider":
            if value not in PROVIDER_CHOICES:
                raise TranslationSettingsError(key, "provider must be one of: " + ", ".join(PROVIDER_CHOICES))
            checked[key] = value
            continue
        if key == "clear_api_key":
            if not isinstance(value, bool):
                raise TranslationSettingsError(key, "clear_api_key must be true or false")
            checked[key] = value
            continue
        if key == "daily_characters":
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_DAILY_CHARACTERS:
                raise TranslationSettingsError(key, f"daily_characters must be a whole number from 0 to {MAX_DAILY_CHARACTERS}")
            checked[key] = value
            continue
        if key not in _TEXT_MAX:
            raise TranslationSettingsError(str(key), f"unknown setting: {key}")
        if not isinstance(value, str) or len(value) > _TEXT_MAX[key] or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise TranslationSettingsError(key, f"{key} must be a string of at most {_TEXT_MAX[key]} characters without control characters")
        text = value.strip()
        if key == "endpoint" and text:
            try:
                text = check_endpoint(text)
            except ValueError as exc:
                raise TranslationSettingsError(key, str(exc)) from exc
        if key == "api_key" and not text:
            raise TranslationSettingsError(key, "api_key must not be empty (use clear_api_key to remove it)")
        checked[key] = text
    if "api_key" in checked and checked.get("clear_api_key"):
        raise TranslationSettingsError("clear_api_key", "api_key and clear_api_key cannot be in one update")
    return checked


def set_admin_settings(conn: sqlite3.Connection, update: dict[str, Any], *, secret_service: SecretService | None = None, updated_by: int | None, now: float | None = None) -> bool:
    """Apply a checked update and commit. Return ``True`` when the service or its address changed (the stored translations of the old service are then of no use). A selected service needs its necessary fields; else ``TranslationSettingsError``.

    A key belongs to one service: when the service changes and the update has no new key, the stored key is removed.
    """
    stored = _stored(conn)
    before = (stored["provider"], stored["endpoint"])
    for key in ("provider", "endpoint", "region", "daily_characters"):
        if key in update:
            stored[key] = update[key]
    provider_changed = stored["provider"] != before[0]
    if update.get("clear_api_key") or (provider_changed and "api_key" not in update):
        stored["secret"] = None
    if "api_key" in update:
        enc = (secret_service or get_secret_service()).encrypt(update["api_key"], SECRET_AAD)
        stored["secret"] = {"ciphertext": enc.ciphertext.hex(), "nonce": enc.nonce.hex(), "key_version": enc.key_version}
    provider = stored["provider"]
    if provider in KEY_REQUIRED and not stored["secret"]:
        raise TranslationSettingsError("api_key", f"the service {provider} needs api_key")
    if provider == "libretranslate" and not stored["endpoint"]:
        raise TranslationSettingsError("endpoint", "the service libretranslate needs endpoint")
    _write_json(conn, SETTING_KEY, stored, updated_by=updated_by, now=now)
    return (stored["provider"], stored["endpoint"]) != before


def settings_view(conn: sqlite3.Connection) -> dict[str, Any]:
    """The settings for the API and the console. The API key is never in the view: ``api_key_set`` says whether one is stored."""
    stored = _stored(conn)
    return {
        "provider": stored["provider"],
        "endpoint": stored["endpoint"],
        "region": stored["region"],
        "api_key_set": bool(stored["secret"]),
        "daily_characters": stored["daily_characters"],
        "last_test": _read_json(conn, TEST_RESULT_KEY),
    }


def selected_provider(conn: sqlite3.Connection) -> str | None:
    """The name of the service that is selected and complete, or ``None``. The function does not decrypt the key."""
    stored = _stored(conn)
    provider = stored["provider"]
    if provider == NO_PROVIDER or (provider in KEY_REQUIRED and not stored["secret"]) or (provider == "libretranslate" and not stored["endpoint"]):
        return None
    return str(provider)


def daily_characters(conn: sqlite3.Connection) -> int:
    return int(_stored(conn)["daily_characters"])


def secret_service_for(settings: Any) -> SecretService:
    """The secret service for the API key: the service of the settings, else the master key of the data directory (as the object storage secret)."""
    service = getattr(settings, "secret_service", None) if settings is not None else None
    if service is not None:
        return service
    data_dir = getattr(settings, "data_dir", None) if settings is not None else None
    return get_secret_service(Path(data_dir) / "auth" / "master.key") if data_dir else get_secret_service()


def active_config(conn: sqlite3.Connection, *, secret_service: SecretService | None = None) -> Any | None:
    """The configuration for a request to the selected service (``translation.providers.ProviderConfig``), or ``None`` when no service is selected or its settings are not complete. A stored key that cannot be decrypted raises ``SecretError``."""
    from ..translation.providers import ProviderConfig

    stored = _stored(conn)
    if selected_provider(conn) is None:
        return None
    return ProviderConfig(provider=str(stored["provider"]), api_key=_decrypt_secret(stored, secret_service), endpoint=stored["endpoint"], region=stored["region"])


def record_test_result(conn: sqlite3.Connection, result: dict[str, Any], *, updated_by: int | None) -> None:
    _write_json(conn, TEST_RESULT_KEY, result, updated_by=updated_by)


__all__ = [
    "DEFAULT_DAILY_CHARACTERS",
    "KEY_REQUIRED",
    "NO_PROVIDER",
    "PROVIDER_CHOICES",
    "SecretError",
    "TranslationSettingsError",
    "active_config",
    "daily_characters",
    "record_test_result",
    "secret_service_for",
    "selected_provider",
    "set_admin_settings",
    "settings_view",
    "validate_update",
]
