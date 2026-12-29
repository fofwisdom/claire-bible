"""Tests for dynamic Gemini generation/STT model discovery, caching, filtering, and routes."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core import provider_manager as pm_mod
from claire.core.config import EMBED_MODEL, Settings
from claire.core.provider_manager import (
    DEFAULT_GEMINI_BASE_MODELS,
    GEMINI_MODELS_CACHE_TTL,
    GEMINI_MODELS_NEGATIVE_TTL,
    PROVIDER_MODELS_CACHE_FILENAME,
    ProviderManager,
    _reset_models_cache_for_tests,
    discover_gemini_models,
    get_cached_gemini_models,
    is_valid_gemini_generation_model_id,
)
from claire.core.stt_models import (
    STT_MODELS,
    effective_stt_model,
    is_live_stt_model,
    is_supported_stt_model,
)
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from tests.auth_helpers import bearer_headers

CANARY_KEY = "AIzaDiscoveryCanaryKey9876543210abcdef"
PUBLIC_URL = "http://127.0.0.1:8765"


def _model(name: str, actions: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        name=f"models/{name}" if not name.startswith("models/") else name,
        supported_actions=actions if actions is not None else ["generateContent"],
    )


@pytest.fixture(autouse=True)
def _clean_cache():
    _reset_models_cache_for_tests()
    yield
    _reset_models_cache_for_tests()


def _install_fake_genai(monkeypatch: pytest.MonkeyPatch, models: list[Any] | None = None, *, error: Exception | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {"calls": 0, "http_options": None, "models": list(models or []), "error": error}

    class _FakeClient:
        def __init__(self, *, api_key: str, http_options: Any = None) -> None:
            state["api_key"] = api_key
            state["http_options"] = http_options
            self.models = SimpleNamespace(list=self._list, count_tokens=lambda *, model, contents: SimpleNamespace(total_tokens=3))

        def _list(self) -> list[Any]:
            state["calls"] += 1
            if state["error"] is not None:
                raise state["error"]
            return list(state["models"])

    class _FakeHttpOptions:
        def __init__(self, *, timeout: int) -> None:
            self.timeout = timeout

    fake_types = SimpleNamespace(HttpOptions=_FakeHttpOptions)
    fake_genai = SimpleNamespace(Client=_FakeClient, types=fake_types)
    fake_google = SimpleNamespace(genai=fake_genai)
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)
    return state


def test_filtering_no_default_pollution_sorting_and_stt_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_models = [
        _model("gemini-2.5-flash-001"),
        _model("gemini-2.5-flash"),
        _model("gemini-3.5-flash-preview"),
        _model("gemini-3.5-flash"),
        _model("gemini-4-argon"),
        _model("gemini-3.1-pro-preview"),
        _model("gemini-3.1-pro"),
        # Excluded non-generation capabilities
        _model("gemini-embedding-001", ["embedContent"]),
        _model("imagen-3.0-generate-002"),
        _model("gemini-imagen-1"),
        _model("gemini-veo-2"),
        _model("gemini-aqa"),
        _model("gemini-2.5-flash-tts"),
        _model("gemini-2.5-flash-audio"),
        _model("gemini-2.5-flash-live"),
        _model("gemini-robotics-er-2-preview"),
        _model("gemini-computer-use-1"),
        _model("gemini-customtools-1"),
        _model("gemini-learnlm-2"),
        _model("gemini-gemma-3"),
        _model("gemini-deep-research-1"),
        _model("gemini-lyria-1"),
        _model("gemini-image-gen"),
        _model("gemini-2.5-flash-image"),
        _model("gemini-nano-banana"),
        _model("gemma-3-27b"),
        _model("gemini-no-gen-action", ["countTokens"]),
        # STT models
        _model("gemini-4-transcribe-live", ["generateContent"]),
        _model("gemini-3.5-transcribe", ["generateContent"]),
        _model("gemini-transcribe-live-1", ["generateContent"]),
    ]
    fake = _install_fake_genai(monkeypatch, raw_models)

    res = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert fake["calls"] == 1
    assert fake["http_options"] is not None
    assert fake["http_options"].timeout == pm_mod.GEMINI_MODELS_FETCH_TIMEOUT_MS
    assert res["source"] == "api"
    assert res["stale"] is False
    assert res["error"] is None
    assert res["ttl_seconds"] == int(GEMINI_MODELS_CACHE_TTL)
    assert isinstance(res["cached_at"], float)

    # Sorted newest major.minor first, stable before preview/exp/dated snapshot.
    assert res["base_models"] == [
        "gemini-4-argon",
        "gemini-3.5-flash",
        "gemini-3.5-flash-preview",
        "gemini-3.1-pro",
        "gemini-3.1-pro-preview",
        "gemini-2.5-flash",
        "gemini-2.5-flash-001",
    ]
    # Defaults are NOT appended when live API returned non-empty generation models.
    assert "gemini-3.8-flash" not in res["base_models"]
    # STT models keep default first, curated order next, then new transcribe models.
    assert res["stt_models"] == [
        "gemini-transcribe-live-1",
        "gemini-3.5-transcribe",
        "gemini-4-transcribe-live",
    ]


def test_cache_disk_persistence_negative_ttl_and_stale_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now_ref = [1_700_000_000.0]
    monkeypatch.setattr(pm_mod.time, "time", lambda: now_ref[0])

    fake = _install_fake_genai(monkeypatch, [_model("gemini-4-flash"), _model("gemini-transcribe-live-1"), _model("gemini-transcribe-2")])
    first = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert first["source"] == "api" and fake["calls"] == 1

    # Disk cache file exists and NEVER contains the raw API key.
    cache_file = tmp_path / PROVIDER_MODELS_CACHE_FILENAME
    assert cache_file.is_file()
    raw_text = cache_file.read_text(encoding="utf-8")
    assert CANARY_KEY not in raw_text
    stored = json.loads(raw_text)
    assert len(stored) == 1

    # Warm in-memory cache hit avoids network.
    cached = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert cached["source"] == "cache" and fake["calls"] == 1
    assert cached["base_models"] == ["gemini-4-flash"]

    # Cold start loads fresh disk cache entry as source="cache".
    _reset_models_cache_for_tests()
    from_disk = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert from_disk["source"] == "cache" and fake["calls"] == 1
    assert from_disk["stt_models"] == ["gemini-transcribe-live-1", "gemini-transcribe-2"]

    # get_cached_gemini_models works with no key (returns non-secret cached catalog) and no network call.
    shared = get_cached_gemini_models(cache_dir=tmp_path)
    assert shared["source"] == "cache" and shared["base_models"] == ["gemini-4-flash"] and fake["calls"] == 1

    # After TTL expires and API fails, serve stale_cache and apply negative cache TTL.
    now_ref[0] += GEMINI_MODELS_CACHE_TTL + 10.0
    fake["error"] = RuntimeError(f"upstream down key={CANARY_KEY}")
    stale = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert stale["source"] == "stale_cache"
    assert stale["stale"] is True
    assert stale["base_models"] == ["gemini-4-flash"]
    assert CANARY_KEY not in (stale["error"] or "")
    assert fake["calls"] == 2

    # Second call within negative TTL does NOT hit API again.
    still_stale = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert still_stale["source"] == "stale_cache" and fake["calls"] == 2

    # After negative TTL expires, retry succeeds and clears stale/error state.
    now_ref[0] += GEMINI_MODELS_NEGATIVE_TTL + 1.0
    fake["error"] = None
    fake["models"] = [_model("gemini-4.1-flash")]
    recovered = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert recovered["source"] == "api" and recovered["stale"] is False and recovered["error"] is None
    assert recovered["base_models"] == ["gemini-4.1-flash"]
    assert fake["calls"] == 3


def test_cold_failure_negative_cache_and_corrupt_disk_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / PROVIDER_MODELS_CACHE_FILENAME
    cache_file.write_text("{not valid json", encoding="utf-8")

    fake = _install_fake_genai(monkeypatch, error=ConnectionError("offline"))
    r1 = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert r1["source"] == "default" and r1["stale"] is False and r1["base_models"] == list(DEFAULT_GEMINI_BASE_MODELS)
    assert r1["stt_models"] == list(STT_MODELS)
    assert fake["calls"] == 1

    r2 = discover_gemini_models(CANARY_KEY, cache_dir=tmp_path)
    assert r2["source"] == "default" and fake["calls"] == 1


def test_stt_model_helpers() -> None:
    assert is_live_stt_model("gemini-transcribe-live-1") is True
    assert is_live_stt_model("gemini-4-transcribe-live") is True
    assert is_live_stt_model("gemini-transcribe-1") is False
    assert is_supported_stt_model("gemini-transcribe-1") is True
    assert is_supported_stt_model("gemini-4-transcribe", extra_allowed=("gemini-4-transcribe",)) is True
    assert is_supported_stt_model("gemini-4-transcribe") is False
    assert is_supported_stt_model("gemini-2.5-flash", extra_allowed=("gemini-2.5-flash",)) is False
    assert effective_stt_model("gemini-4-transcribe", extra_allowed=("gemini-4-transcribe",)) == "gemini-4-transcribe"
    with pytest.raises(ValueError, match="unsupported STT model"):
        effective_stt_model("whisper-1")


def test_merge_payload_skips_discovery_when_unchanged_and_handles_offline_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm = ProviderManager(data_dir=tmp_path / "data", auto_migrate=False)
    pm.save_config({
        "version": 2,
        "active_provider": "gemini",
        "providers": {
            "gemini": {"api_key": CANARY_KEY, "model": "gemini-3.8-flash-medium"},
            "stt": {"enabled": True, "provider": "gemini", "model": "", "language": "auto", "timeout": 600.0},
        },
    })

    calls = 0

    def _counting_discover(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "models": [{"id": "gemini-3.8-flash-medium"}],
            "base_models": list(DEFAULT_GEMINI_BASE_MODELS),
            "stt_models": list(STT_MODELS),
            "source": "default",
            "cached_at": None,
            "ttl_seconds": 3600,
            "stale": False,
            "error": "offline",
        }

    monkeypatch.setattr(pm_mod, "discover_gemini_models", _counting_discover)

    # Updating unrelated fields does NOT trigger discovery.
    pm._merge_payload(pm.get_config(), {"providers": {"gemini": {"min_interval": 2.0}}}, validate_models=True)
    assert calls == 0

    # When offline (source="default"), well-formed new gemini-* IDs are allowed.
    assert is_valid_gemini_generation_model_id("gemini-9.9-flash-medium") is True
    assert is_valid_gemini_generation_model_id("gemini-embedding-001") is False
    assert is_valid_gemini_generation_model_id("gpt-4o") is False

    merged = pm._merge_payload(pm.get_config(), {"providers": {"gemini": {"model": "gemini-9.9-flash-medium"}}}, validate_models=True)
    assert merged["providers"]["gemini"]["model"] == "gemini-9.9-flash-medium"
    assert calls == 1

    # Invalid / non-Gemini names are still rejected.
    for bad in ("bad-model", "gpt-4o", "gemini-embedding-001"):
        with pytest.raises(ValueError):
            pm._merge_payload(pm.get_config(), {"providers": {"gemini": {"model": bad}}}, validate_models=True)


def test_models_routes_and_server_tier_valid_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "claire.db"
    settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_FQDN=PUBLIC_URL,
    )
    pm = pm_mod.get_provider_manager(tmp_path)
    pm.save_config({
        "version": 2,
        "active_provider": "gemini",
        "providers": {"gemini": {"api_key": CANARY_KEY, "model": "gemini-3.8-flash-medium"}},
    })

    fake = _install_fake_genai(monkeypatch, [_model("gemini-5.0-flash"), _model("gemini-transcribe-live-1"), _model("gemini-transcribe-2")])

    owner_headers = bearer_headers(db_file, scope="owner")
    readonly_headers = bearer_headers(db_file, scope="readonly")
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        sess_token = accounts_store.create_account_session(conn, account_id=dbm.ADMIN_ACCOUNT_ID, scope="owner", now=time.time())
    finally:
        conn.close()
    cookie_headers = {"Cookie": f"claire_session={sess_token}", "Origin": PUBLIC_URL}

    app = server.create_app(settings)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        # Anonymous & readonly get 404
        assert client.get("/providers/models").status_code == 404
        assert client.get("/providers/models", headers=readonly_headers).status_code == 404
        assert client.post("/providers/models/refresh").status_code == 404

        # GET /providers includes server_tier_valid and discovery metadata
        prov = client.get("/providers", headers=owner_headers)
        assert prov.status_code == 200
        pdata = prov.json()
        assert "server_tier_valid" in pdata
        assert pdata["providers"]["gemini"]["available_base_models"] == ["gemini-5.0-flash"]
        assert pdata["providers"]["gemini"]["model_discovery"]["source"] == "api"
        assert pdata["providers"]["stt"]["available_models"] == ["gemini-transcribe-live-1", "gemini-transcribe-2"]
        assert fake["calls"] == 1

        # GET /providers/models returns exact catalog shape from cache
        cat = client.get("/providers/models", headers=owner_headers)
        assert cat.status_code == 200
        assert client.head("/providers/models", headers=owner_headers).status_code == 200
        body = cat.json()
        assert body["ok"] is True
        assert body["embed_model"] == EMBED_MODEL
        assert body["stt"]["models"] == ["gemini-transcribe-live-1", "gemini-transcribe-2"]
        assert body["gemini"]["base_models"] == ["gemini-5.0-flash"]
        assert body["gemini"]["source"] == "cache"
        assert set(body["gemini"]) == {"models", "base_models", "source", "cached_at", "ttl_seconds", "stale", "error"}
        assert fake["calls"] == 1

        # POST /providers/models/refresh requires cookie session + same-origin
        assert client.post("/providers/models/refresh", headers={**owner_headers, "Origin": PUBLIC_URL}).status_code == 403
        assert client.post("/providers/models/refresh", headers={"Cookie": f"claire_session={sess_token}"}).status_code == 403

        fake["models"] = [_model("gemini-5.1-flash")]
        ref = client.post("/providers/models/refresh", headers=cookie_headers)
        assert ref.status_code == 200
        rbody = ref.json()
        assert rbody["gemini"]["source"] == "api"
        assert rbody["gemini"]["base_models"] == ["gemini-5.1-flash"]
        assert fake["calls"] == 2

        # POST /providers/test includes stt_models and model_discovery in details
        tested = client.post("/providers/test", headers=cookie_headers, json={"provider": "gemini"})
        assert tested.status_code == 200
        details = tested.json()["details"]
        assert "stt_models" in details
        assert "model_discovery" in details
        assert details["model_discovery"]["source"] == "api"


def test_byok_uses_cached_and_user_discovered_models_without_decrypting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.store import auth_db, provider_keys
    from claire.store.secrets import reset_secret_service

    monkeypatch.setenv("CLAIRE_SECRET_KEY", "22" * 32)
    reset_secret_service()
    db_file = tmp_path / "claire.db"
    settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_FQDN=PUBLIC_URL,
    )
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_byok", display_name="Admin")
        now = time.time()
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) "
            "VALUES (2, 223456789088, 'member_byok', 'member', 'active', 'Member', 0, ?, ?, ?)",
            (now, now, now),
        )
        store.set_setting("mode", "network", updated_by=1)
        conn.commit()
        member_sess = accounts_store.create_account_session(conn, account_id=2, scope="owner", now=now)
    finally:
        conn.close()

    auth_path = auth_db.auth_db_path(tmp_path)
    auth = auth_db.connect_auth_db(auth_path)
    try:
        provider_keys.put_key(auth, account_id=2, provider="gemini", api_key=CANARY_KEY, status="active")
    finally:
        auth.close()

    # Populate disk/memory cache with a newly discovered model under a different (admin) key fingerprint.
    _install_fake_genai(monkeypatch, [_model("gemini-6.0-flash")])
    discover_gemini_models("AIzaAdminCacheSeedKey1234567890abcdef", cache_dir=tmp_path)

    # Block any live fetch when serving GET/PATCH (must reuse cache without decrypting).
    monkeypatch.setattr(pm_mod, "discover_gemini_models", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected live discovery")))

    app = server.create_app(settings)
    headers = {"Cookie": f"claire_session={member_sess}", "Origin": PUBLIC_URL}
    with TestClient(app, base_url=PUBLIC_URL) as client:
        pol = client.get("/api/me/provider-keys?include_policy=1", headers=headers)
        assert pol.status_code == 200
        policy = pol.json()["model_policy"]
        assert "gemini-6.0-flash-medium" in policy["allowed_models"]
        assert policy["model_discovery"]["source"] == "cache"

        ok_patch = client.patch("/api/me/provider-keys", headers=headers, json={"provider": "gemini", "model": "gemini-6.0-flash-medium"})
        assert ok_patch.status_code == 200, ok_patch.text
        assert ok_patch.json()["model_prefs"]["model"] == "gemini-6.0-flash-medium"

        bad_patch = client.patch("/api/me/provider-keys", headers=headers, json={"provider": "gemini", "model": "gpt-4o"})
        assert bad_patch.status_code == 400
        assert bad_patch.json()["error"] == "unsupported_model"

    auth = auth_db.connect_auth_db(auth_path)
    try:
        assert provider_keys.list_key_decryptions(auth, account_id=2, limit=10) == []
    finally:
        auth.close()
    reset_secret_service()
