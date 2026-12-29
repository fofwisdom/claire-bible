"""프로바이더 및 하이퍼스케일러 설정 관리자.

환경변수(.env)에 의존하던 프로바이더 입력 정보(API 키, 모델, 사고수준, 타임아웃 등)를
WebUI에서 관리하는 영구 파일(data/providers.json)로 전환하고,
기존 환경변수 설정을 자동 마이그레이션한 뒤 env 파일의 해당 항목을 안전하게 주석처리한다.
"""

from __future__ import annotations

from collections import OrderedDict
import copy
from dataclasses import dataclass
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Final

from ..accounts.provider_policy import FEATURE_SLOTS, enumerate_gemini_model_variants, split_gemini_model_and_effort
from ..store.vectors import DEFAULT_EMBED_EOS_DATES
from .config import EMBED_MODEL, EMBED_SPACE_ID, ROOT
from .secret_scrub import scrub_text
from .stt_models import (
    DEFAULT_STT_MODEL,
    STT_MODELS,
    effective_stt_model,
    is_gemini_transcribe_model_id,
    is_supported_stt_model,
)

log = logging.getLogger("claire.provider")

PROVIDERS_CONFIG_FILENAME = "providers.json"

DEFAULT_GEMINI_BASE_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-argon",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-pro",
)

DEFAULT_GEMINI_MODELS: tuple[str, ...] = tuple(enumerate_gemini_model_variants(DEFAULT_GEMINI_BASE_MODELS))

PROVIDER_MODELS_CACHE_FILENAME = "provider_models_cache.json"
GEMINI_MODELS_CACHE_TTL = 3600.0
GEMINI_MODELS_NEGATIVE_TTL = 60.0
GEMINI_MODELS_CACHE_MAX_ENTRIES = 32
GEMINI_MODELS_FETCH_TIMEOUT_MS = 10_000

_GEMINI_EXCLUDED_MODEL_SUBSTRINGS: Final[tuple[str, ...]] = (
    "embedding",
    "imagen",
    "veo",
    "aqa",
    "tts",
    "audio",
    "transcribe",
    "live",
    "robotics",
    "computer-use",
    "customtools",
    "learnlm",
    "gemma",
    "deep-research",
    "lyria",
    "image-",
    "-image",
    "nano-banana",
)
_GEMINI_MODEL_ID_RE: Final = re.compile(r"^gemini-[a-z0-9][a-z0-9._-]{1,80}$")
_GEMINI_VERSION_RE: Final = re.compile(r"^gemini-(\d+)(?:\.(\d+))?(?=$|-)")
_GEMINI_UNSTABLE_RE: Final = re.compile(r"(?:-preview\b|-exp\b|-\d{2}-\d{2}(?:$|-)|-\d{4}(?:$|-)|-\d{3}$)")


@dataclass(frozen=True, slots=True)
class _ModelCacheEntry:
    cached_at: float
    base_models: tuple[str, ...]
    stt_models: tuple[str, ...]


_MODELS_CACHE_LOCK = threading.Lock()
_GEMINI_MODELS_POSITIVE_CACHE: OrderedDict[str, _ModelCacheEntry] = OrderedDict()
_GEMINI_MODELS_NEGATIVE_CACHE: OrderedDict[str, tuple[float, str]] = OrderedDict()


def is_running_in_container() -> bool:
    """Return True when the current process runs inside a container runtime."""
    return Path("/.dockerenv").is_file() or os.environ.get("CLAIRE_APP_ROOT") == "/app"


def is_valid_gemini_generation_model_id(model_id: str) -> bool:
    """Return True when ``model_id`` is a well-formed Gemini text-generation identifier."""
    clean = str(model_id or "").strip()
    if not clean:
        return False
    base_model, _ = split_gemini_model_and_effort(clean)
    low = base_model.lower()
    if not _GEMINI_MODEL_ID_RE.match(low):
        return False
    return not any(skip in low for skip in _GEMINI_EXCLUDED_MODEL_SUBSTRINGS)


def _sort_gemini_base_models(models: list[str]) -> list[str]:
    """Sort Gemini base models newest version first, stable before preview/exp/dated snapshots."""
    unique: list[str] = []
    seen: set[str] = set()
    for m in models:
        clean = str(m or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique.append(clean)

    def _sort_key(mid: str) -> tuple[int, int, int, str]:
        low = mid.lower()
        match = _GEMINI_VERSION_RE.match(low)
        major = int(match.group(1)) if match else 0
        minor = int(match.group(2)) if (match and match.group(2) is not None) else 0
        unstable = 1 if _GEMINI_UNSTABLE_RE.search(low) else 0
        return (-major, -minor, unstable, low)

    return sorted(unique, key=_sort_key)


def _order_stt_models(discovered: list[str]) -> list[str]:
    """Order discovered STT models: default first, curated order for known models, then new transcribe models."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in discovered:
        mid = str(item or "").strip()
        if mid and mid not in seen and is_gemini_transcribe_model_id(mid):
            seen.add(mid)
            cleaned.append(mid)
    if not cleaned:
        return list(STT_MODELS)
    ordered: list[str] = []
    if DEFAULT_STT_MODEL in seen:
        ordered.append(DEFAULT_STT_MODEL)
    for curated in STT_MODELS:
        if curated in seen and curated not in ordered:
            ordered.append(curated)
    extras = sorted(mid for mid in cleaned if mid not in ordered)
    ordered.extend(extras)
    return ordered


def list_gemini_base_models() -> list[str]:
    """Return curated Google AI Studio base model names."""
    return list(DEFAULT_GEMINI_BASE_MODELS)


def list_gemini_models() -> list[str]:
    """Return curated Google AI Studio generation models enumerated with embedded effort levels."""
    return enumerate_gemini_model_variants(list_gemini_base_models())


def _allowed_gemini_models(disc: dict[str, Any] | None = None, *, extra: set[str] | None = None) -> set[str]:
    """Return allowed enumerated and legacy bare Google AI Studio generation model names."""
    info = disc or {}
    allowed = (
        {m["id"] for m in info.get("models", ()) if isinstance(m, dict) and m.get("id")}
        | {str(m) for m in info.get("base_models", ()) if str(m).strip()}
        | set(list_gemini_models())
        | set(list_gemini_base_models())
    )
    if extra:
        allowed |= {str(m).strip() for m in extra if str(m or "").strip()}
    return allowed


def _model_discovery_meta(disc: dict[str, Any]) -> dict[str, Any]:
    """Return the compact cache/discovery metadata object for API responses."""
    return {
        "source": disc.get("source", "default"),
        "cached_at": disc.get("cached_at"),
        "ttl_seconds": int(disc.get("ttl_seconds", GEMINI_MODELS_CACHE_TTL)),
        "stale": bool(disc.get("stale", False)),
        "error": disc.get("error"),
    }


def _reset_models_cache_for_tests() -> None:
    """Clear in-memory model discovery positive and negative caches."""
    with _MODELS_CACHE_LOCK:
        _GEMINI_MODELS_POSITIVE_CACHE.clear()
        _GEMINI_MODELS_NEGATIVE_CACHE.clear()


def _validate_provider_model(
    provider_name: str, field_name: str, value: str, allowed: set[str]
) -> None:
    if value not in allowed:
        if not allowed:
            raise ValueError(f"{provider_name} {field_name}('{value}')의 지원 여부를 확인할 수 없어 변경할 수 없습니다.")
        raise ValueError(
            f"지원되지 않는 {provider_name} {field_name} 입니다: '{value}'. "
            f"지원 목록: {', '.join(sorted(m or '(계정 기본)' for m in allowed))}"
        )


def _probe_gemini_model(api_key: str, model_name: str) -> tuple[bool, int | None, str | None]:
    """Check whether a Gemini API key and model respond to token counting."""
    try:
        from google import genai

        api_model, _ = split_gemini_model_and_effort(model_name)
        client = genai.Client(api_key=api_key)
        res = client.models.count_tokens(model=api_model, contents="ping")
        return True, getattr(res, "total_tokens", None), None
    except Exception as exc:
        return False, None, str(exc)

ALLOWED_EMBED_TASK_TYPES: tuple[str, ...] = (
    "SEMANTIC_SIMILARITY",
    "RETRIEVAL_DOCUMENT",
    "RETRIEVAL_QUERY",
    "CLASSIFICATION",
    "CLUSTERING",
)

# Old keys of the jev block. Jev has only the shadow role (owner decision 2026-11-20): a stored or sent value of these keys has no effect.
RETIRED_JEV_KEYS: frozenset[str] = frozenset({"mode", "filter_threshold", "auto_merge_threshold"})

ALLOWED_ROUTE_PROVIDERS: tuple[str, ...] = ("inherit", "gemini", "mock")

REMOVED_FALLBACK_CATALOG: tuple[dict[str, str], ...] = (
    {"id": "F2", "location": "gemini_provider.extract", "behavior": "Interactions schema failure fell back to plain text _extract_json_fallback", "status": "REMOVED"},
    {"id": "F3", "location": "gemini extract", "behavior": "Preface summary was silently overwritten with key_claims", "status": "REMOVED"},
    {"id": "F6", "location": "ingest/pipeline._embed", "behavior": "Embedding API error was swallowed and saved without vector", "status": "REMOVED"},
    {"id": "F8", "location": "gemini.embed", "behavior": "Error stripped EmbedContentConfig (dropped task_type and projection space)", "status": "REMOVED"},
    {"id": "F9", "location": "classifier.py & classify_paper", "behavior": "Cross-provider CLI scan and regex heuristic fallback on error", "status": "REMOVED"},
    {"id": "F10", "location": "ingest/pdf & youtube", "behavior": "Non-LLM PDF/transcript parser fallback", "status": "OUT_OF_SCOPE"},
)

DEFAULT_FEATURE_ROUTING: dict[str, dict[str, str]] = {
    slot: {"provider": "inherit", "model": "", "effort": ""} for slot in FEATURE_SLOTS
}

# Version 2 (ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md P2): the STT language "auto" sends the preferred languages of the job as hints. In version 1 the value "ko" (the default) meant automatic detection; ``get_config`` reads it as "auto".
PROVIDERS_CONFIG_VERSION = 2

DEFAULT_PROVIDERS_CONFIG: dict[str, Any] = {
    "version": PROVIDERS_CONFIG_VERSION,
    "active_provider": "mock",
    "feature_routing": copy.deepcopy(DEFAULT_FEATURE_ROUTING),
    "providers": {
        "gemini": {
            "api_key": "",
            "model": "gemini-3.1-flash-lite-medium",
            "effort": "medium",
            "embed_task_type": "SEMANTIC_SIMILARITY",
            "min_interval": 4.0,
            "max_retries": 5,
        },
        "jev": {
            "enabled": False,
            "api_key": "",
            "base_url": "https://api.typesafe.ai/v1",
            "timeout": 15.0,
            "model": "jev-latest",
        },
        "stt": {
            "enabled": True,
            "provider": "gemini",
            "model": "",
            "language": "auto",
            "timeout": 600.0,
        },
    },
    "updated_at": 0.0,
}

MIGRATED_ENV_VARS: set[str] = {
    # Active provider selection
    "CLAIRE_PROVIDER",
    # Gemini
    "GEMINI_API_KEY",
    "CLAIRE_GEMINI_MODEL",
    "CLAIRE_GEMINI_EFFORT",
    "CLAIRE_GEMINI_MIN_INTERVAL",
    "CLAIRE_GEMINI_MAX_RETRIES",
    # Jev
    "CLAIRE_ENABLE_JEV",
    "CLAIRE_JEV_API_KEY",
    "CLAIRE_JEV_BASE_URL",
    "CLAIRE_JEV_TIMEOUT",
    "CLAIRE_JEV_MODEL",
    # STT
    "CLAIRE_ENABLE_VIDEO_TRANSCRIPTION",
    "CLAIRE_STT_MODEL",
    "CLAIRE_STT_LANGUAGE",
    "CLAIRE_STT_TIMEOUT",
}

SUPPORTED_ACTIVE_PROVIDERS = ("mock", "gemini")

def _key_fingerprint(api_key: str) -> str:
    """Return a non-reversible SHA-256 prefix fingerprint for caching without storing raw keys."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:32]


def _resolve_cache_path(cache_dir: str | Path | None) -> Path | None:
    if cache_dir is None:
        return None
    base = Path(cache_dir)
    if not base.is_absolute():
        base = (ROOT / base).resolve()
    return base / PROVIDER_MODELS_CACHE_FILENAME


def _load_disk_cache(cache_path: Path | None) -> dict[str, _ModelCacheEntry]:
    if cache_path is None or not cache_path.is_file():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.debug("Ignoring unreadable model cache %s: %s", cache_path, exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, _ModelCacheEntry] = {}
    for fp, item in raw.items():
        if not isinstance(fp, str) or not fp or not isinstance(item, dict):
            continue
        cached_at = item.get("cached_at")
        base_models = item.get("base_models")
        stt_models = item.get("stt_models")
        if (
            isinstance(cached_at, bool)
            or not isinstance(cached_at, (int, float))
            or not isinstance(base_models, list)
        ):
            continue
        clean_base = tuple(str(m).strip() for m in base_models if isinstance(m, str) and str(m).strip())
        if not clean_base:
            continue
        clean_stt = (
            tuple(str(m).strip() for m in stt_models if isinstance(m, str) and str(m).strip())
            if isinstance(stt_models, list)
            else ()
        )
        out[fp] = _ModelCacheEntry(
            cached_at=float(cached_at),
            base_models=clean_base,
            stt_models=clean_stt or tuple(STT_MODELS),
        )
    return out


def _save_disk_cache_entry(cache_path: Path | None, fp: str, entry: _ModelCacheEntry) -> None:
    if cache_path is None:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        existing = _load_disk_cache(cache_path)
        existing[fp] = entry
        if len(existing) > GEMINI_MODELS_CACHE_MAX_ENTRIES:
            trimmed = sorted(existing.items(), key=lambda kv: kv[1].cached_at, reverse=True)[:GEMINI_MODELS_CACHE_MAX_ENTRIES]
            existing = dict(trimmed)
        payload = {
            k: {
                "cached_at": v.cached_at,
                "base_models": list(v.base_models),
                "stt_models": list(v.stt_models),
            }
            for k, v in existing.items()
        }
        raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile("w", dir=cache_path.parent, delete=False, encoding="utf-8") as tf:
            tf.write(raw_json)
            tmp_name = tf.name
        os.replace(tmp_name, cache_path)
    except Exception as exc:
        log.debug("Failed to persist model cache %s: %s", cache_path, exc)


def _format_discovery(
    base_models: list[str] | tuple[str, ...],
    stt_models: list[str] | tuple[str, ...],
    *,
    source: str,
    cached_at: float | None,
    stale: bool,
    error: str | None,
) -> dict[str, Any]:
    base_list = list(base_models)
    stt_list = list(stt_models) if stt_models else list(STT_MODELS)
    return {
        "models": [{"id": v} for v in enumerate_gemini_model_variants(base_list)],
        "base_models": base_list,
        "stt_models": stt_list,
        "source": source,
        "cached_at": cached_at,
        "ttl_seconds": int(GEMINI_MODELS_CACHE_TTL),
        "stale": bool(stale),
        "error": error,
    }


def _store_positive_cache(fp: str, entry: _ModelCacheEntry) -> None:
    with _MODELS_CACHE_LOCK:
        _GEMINI_MODELS_NEGATIVE_CACHE.pop(fp, None)
        _GEMINI_MODELS_POSITIVE_CACHE[fp] = entry
        _GEMINI_MODELS_POSITIVE_CACHE.move_to_end(fp)
        while len(_GEMINI_MODELS_POSITIVE_CACHE) > GEMINI_MODELS_CACHE_MAX_ENTRIES:
            _GEMINI_MODELS_POSITIVE_CACHE.popitem(last=False)


def _store_negative_cache(fp: str, failed_at: float, error: str) -> None:
    with _MODELS_CACHE_LOCK:
        _GEMINI_MODELS_NEGATIVE_CACHE[fp] = (failed_at, error)
        _GEMINI_MODELS_NEGATIVE_CACHE.move_to_end(fp)
        while len(_GEMINI_MODELS_NEGATIVE_CACHE) > GEMINI_MODELS_CACHE_MAX_ENTRIES:
            _GEMINI_MODELS_NEGATIVE_CACHE.popitem(last=False)


def _build_genai_client(api_key: str, *, timeout_ms: int = GEMINI_MODELS_FETCH_TIMEOUT_MS) -> Any:
    """Create a google-genai client with an explicit HTTP timeout when supported."""
    from google import genai

    try:
        from google.genai import types

        http_opts = types.HttpOptions(timeout=timeout_ms)
        return genai.Client(api_key=api_key, http_options=http_opts)
    except (ImportError, AttributeError, TypeError):
        try:
            return genai.Client(api_key=api_key, http_options={"timeout": timeout_ms})
        except TypeError:
            return genai.Client(api_key=api_key)


def get_cached_gemini_models(api_key: str = "", *, cache_dir: str | Path | None = None) -> dict[str, Any]:
    """Return cached Gemini generation and STT models without making network requests or exposing keys."""
    clean_key = str(api_key or "").strip()
    cache_path = _resolve_cache_path(cache_dir)
    now = time.time()
    entry: _ModelCacheEntry | None = None

    if clean_key and "••" not in clean_key:
        fp = _key_fingerprint(clean_key)
        with _MODELS_CACHE_LOCK:
            mem = _GEMINI_MODELS_POSITIVE_CACHE.get(fp)
            if mem is not None:
                _GEMINI_MODELS_POSITIVE_CACHE.move_to_end(fp)
                entry = mem
        disk = _load_disk_cache(cache_path).get(fp)
        if disk is not None and (entry is None or disk.cached_at > entry.cached_at):
            entry = disk
            _store_positive_cache(fp, disk)
    else:
        candidates: list[_ModelCacheEntry] = []
        with _MODELS_CACHE_LOCK:
            candidates.extend(_GEMINI_MODELS_POSITIVE_CACHE.values())
        candidates.extend(_load_disk_cache(cache_path).values())
        if candidates:
            entry = max(candidates, key=lambda e: e.cached_at)

    if entry is None:
        return _format_discovery(
            DEFAULT_GEMINI_BASE_MODELS,
            STT_MODELS,
            source="default",
            cached_at=None,
            stale=False,
            error=None,
        )

    is_stale = (now - entry.cached_at) >= GEMINI_MODELS_CACHE_TTL
    return _format_discovery(
        entry.base_models,
        entry.stt_models,
        source="stale_cache" if is_stale else "cache",
        cached_at=entry.cached_at,
        stale=is_stale,
        error=None,
    )


def discover_gemini_models(
    api_key: str = "",
    *,
    force_refresh: bool = False,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Query Google AI Studio (models.list) for supported generation and STT models with caching."""
    clean_key = str(api_key or "").strip()
    default_base = list(DEFAULT_GEMINI_BASE_MODELS)
    default_stt = list(STT_MODELS)
    if not clean_key or "••" in clean_key:
        return _format_discovery(
            default_base,
            default_stt,
            source="default",
            cached_at=None,
            stale=False,
            error=None,
        )

    fp = _key_fingerprint(clean_key)
    cache_path = _resolve_cache_path(cache_dir)
    now = time.time()

    with _MODELS_CACHE_LOCK:
        cached_entry = _GEMINI_MODELS_POSITIVE_CACHE.get(fp)
        if cached_entry is not None:
            _GEMINI_MODELS_POSITIVE_CACHE.move_to_end(fp)
        neg_entry = _GEMINI_MODELS_NEGATIVE_CACHE.get(fp)
        if neg_entry is not None:
            _GEMINI_MODELS_NEGATIVE_CACHE.move_to_end(fp)

    if cache_path is not None:
        disk_entry = _load_disk_cache(cache_path).get(fp)
        if disk_entry is not None and (cached_entry is None or disk_entry.cached_at > cached_entry.cached_at):
            cached_entry = disk_entry
            _store_positive_cache(fp, disk_entry)

    if not force_refresh:
        if cached_entry is not None and (now - cached_entry.cached_at) < GEMINI_MODELS_CACHE_TTL:
            return _format_discovery(
                cached_entry.base_models,
                cached_entry.stt_models,
                source="cache",
                cached_at=cached_entry.cached_at,
                stale=False,
                error=None,
            )
        if neg_entry is not None and (now - neg_entry[0]) < GEMINI_MODELS_NEGATIVE_TTL:
            if cached_entry is not None:
                return _format_discovery(
                    cached_entry.base_models,
                    cached_entry.stt_models,
                    source="stale_cache",
                    cached_at=cached_entry.cached_at,
                    stale=True,
                    error=neg_entry[1],
                )
            return _format_discovery(
                default_base,
                default_stt,
                source="default",
                cached_at=None,
                stale=False,
                error=neg_entry[1],
            )

    try:
        client = _build_genai_client(clean_key)
        gen_base_ids: list[str] = []
        stt_found: list[str] = []
        for item in client.models.list():
            raw_name = str(getattr(item, "name", "") or "").strip()
            mid = raw_name.removeprefix("models/").strip()
            if not mid:
                continue
            low = mid.lower()
            if low.startswith("gemini-") and "transcribe" in low:
                if mid not in stt_found:
                    stt_found.append(mid)
                continue
            if not low.startswith("gemini-"):
                continue
            if any(skip in low for skip in _GEMINI_EXCLUDED_MODEL_SUBSTRINGS):
                continue
            actions = [
                str(a)
                for a in (
                    getattr(item, "supported_actions", None)
                    or getattr(item, "supported_generation_methods", None)
                    or []
                )
            ]
            if actions and "generateContent" not in actions:
                continue
            if mid not in gen_base_ids:
                gen_base_ids.append(mid)

        final_base = _sort_gemini_base_models(gen_base_ids) if gen_base_ids else default_base
        final_stt = _order_stt_models(stt_found)
        entry = _ModelCacheEntry(
            cached_at=now,
            base_models=tuple(final_base),
            stt_models=tuple(final_stt),
        )
        _store_positive_cache(fp, entry)
        _save_disk_cache_entry(cache_path, fp, entry)
        return _format_discovery(
            final_base,
            final_stt,
            source="api",
            cached_at=now,
            stale=False,
            error=None,
        )
    except Exception as exc:
        err_msg = scrub_text(f"{type(exc).__name__}: {exc}", extra=(clean_key,))
        _store_negative_cache(fp, now, err_msg)
        if cached_entry is not None:
            return _format_discovery(
                cached_entry.base_models,
                cached_entry.stt_models,
                source="stale_cache",
                cached_at=cached_entry.cached_at,
                stale=True,
                error=err_msg,
            )
        return _format_discovery(
            default_base,
            default_stt,
            source="default",
            cached_at=None,
            stale=False,
            error=err_msg,
        )


def comment_out_env_file(file_path: Path, keys_to_comment: set[str]) -> int:
    """주어진 env 파일에서 keys_to_comment에 해당하는 활성 환경변수 할당 라인을 주석처리한다.

    이미 주석(#) 처리된 라인은 건너뛰고, 원본 포맷과 미해당 설정을 유지한다.
    반환값: 주석 처리된 라인 수.
    """
    if not file_path.is_file():
        return 0

    try:
        content = file_path.read_text(encoding="utf-8")
    except Exception as exc:
        log.warning("Failed to read env file %s for commenting: %s", file_path, exc)
        return 0

    lines = content.splitlines(keepends=True)
    new_lines: list[str] = []
    commented_count = 0

    line_re = re.compile(r"^(\s*)(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            new_lines.append(line)
            continue

        m = line_re.match(line)
        if m:
            indent, var_name, rest = m.groups()
            if var_name in keys_to_comment:
                commented_count += 1
                endl = "\n" if line.endswith("\n") else ""
                new_line = (
                    f"{indent}# {var_name}={rest.rstrip(chr(13) + chr(10))}  "
                    f"# Migrated to {PROVIDERS_CONFIG_FILENAME}{endl}"
                )
                new_lines.append(new_line)
                continue

        new_lines.append(line)

    if commented_count > 0:
        try:
            file_path.write_text("".join(new_lines), encoding="utf-8")
            log.info("Commented out %d migrated variables in %s", commented_count, file_path)
        except Exception as exc:
            log.warning("Failed to write commented env file %s: %s", file_path, exc)

    return commented_count


def _parse_env_file_values(file_path: Path) -> dict[str, str]:
    """간단한 dotenv 파서 — 파일에서 KEY=VALUE 쌍을 추출한다."""
    if not file_path.is_file():
        return {}
    res: dict[str, str] = {}
    line_re = re.compile(r"^(\s*)(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")
    try:
        for line in file_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = line_re.match(line)
            if m:
                _, k, v = m.groups()
                v = v.strip()
                if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                    v = v[1:-1]
                res[k] = v
    except Exception:
        pass
    return res


class ProviderManager:
    """data/providers.json 파일 기반의 프로바이더 설정 관리자."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        auto_migrate: bool = True,
        env_files: list[Path] | None = None,
    ) -> None:
        if data_dir is not None:
            p = Path(data_dir)
            self.data_dir = p if p.is_absolute() else (ROOT / p).resolve()
        else:
            cand = os.environ.get("CB_DATA_DIR") or os.environ.get("CLAIRE_DB_PATH")
            if cand:
                p = Path(cand)
                p = p.parent if cand.endswith(".db") else p
                self.data_dir = p if p.is_absolute() else (ROOT / p).resolve()
            else:
                self.data_dir = (ROOT / "data").resolve()

        self.registry_path = self.data_dir / PROVIDERS_CONFIG_FILENAME
        self._env_files = env_files or [ROOT / ".env", ROOT / ".env.dev"]
        if auto_migrate:
            self.migrate_from_env_if_needed()

    def get_config(self) -> dict[str, Any]:
        """디스크에서 providers.json 설정을 로드하거나 기본값을 반환한다."""
        if not self.registry_path.is_file():
            return copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)

        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)

            cfg = copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)
            cfg["version"] = raw.get("version", 1)
            cfg["active_provider"] = raw.get("active_provider", cfg["active_provider"])
            cfg["updated_at"] = raw.get("updated_at", 0.0)

            raw_providers = raw.get("providers", {})
            if isinstance(raw_providers, dict):
                for prov_name, prov_defaults in cfg["providers"].items():
                    if prov_name in raw_providers and isinstance(raw_providers[prov_name], dict):
                        prov_defaults.update(raw_providers[prov_name])
                # The embedding model is fixed (EMD1): an old stored value is ignored and the next save drops it.
                cfg["providers"]["gemini"].pop("embed_model", None)
                # A provider block that this version does not know (for example a retired provider) stays in the file as data. No code reads it.
                for prov_name, prov_val in raw_providers.items():
                    if prov_name not in cfg["providers"] and isinstance(prov_val, dict):
                        cfg["providers"][prov_name] = prov_val

            if "feature_routing" in raw:
                cfg["feature_routing"] = self._normalize_feature_routing(raw.get("feature_routing"))

            # A top-level block that this version does not know (for example the personal CLI block of a retired feature) stays in the file as data. No code reads it.
            for key, value in raw.items():
                if key not in cfg:
                    cfg[key] = copy.deepcopy(value)

            if not isinstance(cfg["version"], int) or cfg["version"] < PROVIDERS_CONFIG_VERSION:
                stt = cfg["providers"].get("stt")
                if isinstance(stt, dict) and str(stt.get("language") or "").strip().lower() in ("", "ko", "auto"):
                    stt["language"] = "auto"
                cfg["version"] = PROVIDERS_CONFIG_VERSION
            return cfg
        except Exception as exc:
            log.warning("Failed to load %s: %s. Using default config.", self.registry_path, exc)
            return copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)

    def save_config(self, config: dict[str, Any]) -> None:
        """providers.json 설정을 원자적(atomic write)으로 저장한다."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        config["updated_at"] = time.time()
        raw_json = json.dumps(config, ensure_ascii=False, indent=2)
        with tempfile.NamedTemporaryFile("w", dir=self.data_dir, delete=False, encoding="utf-8") as tf:
            tf.write(raw_json)
            tmp_name = tf.name
        os.replace(tmp_name, self.registry_path)
        log.info("Saved provider configuration to %s", self.registry_path)

    def get_sanitized_config(self) -> dict[str, Any]:
        """WebUI 전달용으로 민감한 API 키를 마스킹하고 환경 감지 정보를 보강하여 반환한다."""
        cfg = self.get_config()
        # The Web UI gets only the blocks that this version knows. Unknown blocks can hold old credentials.
        out = {key: copy.deepcopy(value) for key, value in cfg.items() if key in DEFAULT_PROVIDERS_CONFIG}
        out["providers"] = {name: copy.deepcopy(value) for name, value in cfg.get("providers", {}).items() if name in DEFAULT_PROVIDERS_CONFIG["providers"]}
        providers = out["providers"]

        # Google AI Studio (Gemini)
        gem_disc: dict[str, Any] | None = None
        if "gemini" in providers:
            g = providers["gemini"]
            key = str(g.get("api_key") or "")
            g["has_api_key"] = bool(key.strip())
            g["api_key"] = "••••••••" if g["has_api_key"] else ""
            gem_disc = discover_gemini_models(key, cache_dir=self.data_dir)
            g["available_models"] = gem_disc["models"]
            g["available_base_models"] = gem_disc["base_models"]
            g["models_source"] = gem_disc["source"]
            g["model_discovery"] = _model_discovery_meta(gem_disc)
            if gem_disc.get("error"):
                g["models_error"] = gem_disc["error"]

        # STT: dynamically discovered transcribe models (or curated STT_MODELS fallback); the first is the default model.
        if "stt" in providers:
            stt = providers["stt"]
            stt_models = list(gem_disc["stt_models"]) if gem_disc is not None else list(STT_MODELS)
            stt["available_models"] = stt_models
            try:
                stt["model"] = effective_stt_model(stt.get("model"), extra_allowed=stt_models)
            except ValueError:
                stt["model"] = str(stt.get("model") or "").strip()

        # Jev
        if "jev" in providers:
            jev = providers["jev"]
            key = str(jev.get("api_key") or "")
            jev["has_api_key"] = bool(key.strip())
            jev["api_key"] = "••••••••" if jev["has_api_key"] else ""

        out["capabilities"] = self._evaluate_capabilities(cfg)
        out["feature_routing"] = self._normalize_feature_routing(cfg.get("feature_routing"))
        out["feature_slots"] = list(FEATURE_SLOTS)
        out["server_active_providers"] = list(SUPPORTED_ACTIVE_PROVIDERS)
        out["server_route_providers"] = list(ALLOWED_ROUTE_PROVIDERS)
        out["embed_task_types"] = list(ALLOWED_EMBED_TASK_TYPES)
        out["lineage_summary"] = self.get_lineage_summary(cfg)
        return out

    @staticmethod
    def _normalize_feature_routing(raw_routing: Any) -> dict[str, dict[str, str]]:
        """Normalize per-feature routing configuration onto all known feature slots."""
        out = copy.deepcopy(DEFAULT_FEATURE_ROUTING)
        if not isinstance(raw_routing, dict):
            return out
        for slot in FEATURE_SLOTS:
            entry = raw_routing.get(slot)
            # The slot "embed" has no route: the embedding model is fixed (EMD1). An old stored route is ignored.
            if slot == "embed" or not isinstance(entry, dict):
                continue
            prov = str(entry.get("provider") or "inherit").strip().lower() or "inherit"
            model = str(entry.get("model") or "").strip()
            effort = str(entry.get("effort") or "").strip().lower()
            out[slot] = {"provider": prov, "model": model, "effort": effort}
        return out

    def get_lineage_summary(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compute effective pipeline stages, JEV telemetry, and recent document model lineage."""
        import sqlite3

        snap = cfg if cfg is not None else self.get_config()
        providers = snap.get("providers", {})
        active = str(snap.get("active_provider") or "mock").strip().lower()
        routing = self._normalize_feature_routing(snap.get("feature_routing"))
        jev_cfg = providers.get("jev", {})

        def _base_model(prov_name: str, slot: str) -> tuple[str, str]:
            if prov_name == "gemini":
                if slot == "embed":
                    return EMBED_MODEL, ""
                gem_m = str(providers.get("gemini", {}).get("model") or "")
                _, gem_embedded_eff = split_gemini_model_and_effort(gem_m)
                return gem_m, gem_embedded_eff or str(providers.get("gemini", {}).get("effort") or "")
            if prov_name == "mock":
                return "mock", ""
            return "", ""

        effective_slots: dict[str, dict[str, str]] = {}
        for slot in FEATURE_SLOTS:
            r = routing[slot]
            eff_prov = active if r["provider"] == "inherit" else r["provider"]
            base_m, base_e = _base_model(eff_prov, slot)
            eff_model = r["model"] or base_m
            eff_effort = r["effort"] or base_e
            if eff_prov == "gemini" and slot != "embed":
                _, slot_embedded_eff = split_gemini_model_and_effort(eff_model)
                if slot_embedded_eff:
                    eff_effort = slot_embedded_eff
            effective_slots[slot] = {
                "provider": eff_prov,
                "model": eff_model,
                "effort": eff_effort,
                "inherited": str(r["provider"] == "inherit").lower(),
            }

        recent_docs: list[dict[str, Any]] = []
        extraction_models: list[dict[str, Any]] = []
        # Jev has the shadow role only; its results are in the decision record of each document (documents.meta.resolution_log) and in the model lineage of each document.
        jev_stats: dict[str, Any] = {
            "enabled": bool(jev_cfg.get("enabled", False)),
            "role": "shadow",
            "model": str(jev_cfg.get("model") or "jev-latest"),
        }

        db_candidates = []
        env_db = os.environ.get("CLAIRE_DB_PATH")
        if env_db:
            db_candidates.append(Path(env_db))
        db_candidates.append(self.data_dir / "claire.db")
        db_path = next((p for p in db_candidates if p.is_file()), None)

        if db_path is not None:
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
                conn.row_factory = sqlite3.Row
                try:
                    # The pipeline writes doc.meta["model_lineage"] into documents.meta (ingest/pipeline.py, step 11 of EXTRACTION.md §1).
                    rows = conn.execute("SELECT id, title, meta, fetched_at FROM documents WHERE meta LIKE '%\"model_lineage\"%' ORDER BY fetched_at DESC LIMIT 20").fetchall()
                    for row in rows:
                        try:
                            meta = json.loads(row["meta"] or "{}")
                        except ValueError:
                            continue
                        if isinstance(meta, dict) and isinstance(meta.get("model_lineage"), dict):
                            recent_docs.append({
                                "id": row["id"],
                                "title": row["title"],
                                "fetched_at": row["fetched_at"],
                                "lineage": meta["model_lineage"],
                            })
                    for er in conn.execute("SELECT provider, model, COUNT(*) AS cnt FROM extractions GROUP BY provider, model ORDER BY cnt DESC LIMIT 12").fetchall():
                        extraction_models.append({"provider": er["provider"], "model": er["model"], "count": int(er["cnt"])})
                finally:
                    conn.close()
            except Exception as exc:
                log.debug("lineage summary db read skipped: %s", exc)

        return {
            "effective_slots": effective_slots,
            "jev": jev_stats,
            "fallbacks": list(REMOVED_FALLBACK_CATALOG),
            "embedding_lifecycle": {
                "active_model": EMBED_MODEL,
                "active_space_id": EMBED_SPACE_ID,
                "output_dimensionality": 3072,
                "eos_date": DEFAULT_EMBED_EOS_DATES.get(EMBED_MODEL),
            },
            "recent_documents": recent_docs,
            "extraction_models": extraction_models,
        }

    def _merge_payload(self, base: dict[str, Any], payload: dict[str, Any], *, validate_models: bool = True) -> dict[str, Any]:
        """Merge an incoming provider update payload onto a config snapshot."""
        merged = copy.deepcopy(base)
        curr_providers = merged.setdefault("providers", {})

        if "active_provider" in payload:
            act = str(payload["active_provider"]).strip().lower()
            if act not in SUPPORTED_ACTIVE_PROVIDERS:
                raise ValueError(
                    f"지원되지 않는 active_provider 입니다: '{act}'. "
                    f"지원 목록: {', '.join(SUPPORTED_ACTIVE_PROVIDERS)}"
                )
            merged["active_provider"] = act

        incoming_providers = payload.get("providers", {})
        incoming_routing = payload.get("feature_routing")
        needs_gem_model = isinstance(incoming_providers, dict) and isinstance(incoming_providers.get("gemini"), dict) and "model" in incoming_providers["gemini"]
        needs_stt_model = isinstance(incoming_providers, dict) and isinstance(incoming_providers.get("stt"), dict) and "model" in incoming_providers["stt"]
        needs_routing_model = isinstance(incoming_routing, dict) and any(
            slot != "embed" and isinstance(raw_slot, dict) and str(raw_slot.get("model") or "").strip()
            for slot, raw_slot in incoming_routing.items()
        )
        cached_disc: dict[str, Any] | None = None

        def _get_disc(api_key_override: str | None = None) -> dict[str, Any]:
            nonlocal cached_disc
            gem_key_for_check = str(
                api_key_override
                if api_key_override is not None
                else curr_providers.get("gemini", {}).get("api_key") or ""
            ).strip()
            if "••" in gem_key_for_check:
                gem_key_for_check = str(curr_providers.get("gemini", {}).get("api_key") or "").strip()
            if api_key_override is not None or cached_disc is None:
                disc = discover_gemini_models(gem_key_for_check, cache_dir=self.data_dir)
                if api_key_override is None:
                    cached_disc = disc
                return disc
            return cached_disc

        if isinstance(incoming_providers, dict):
            for name, inc_data in incoming_providers.items():
                if not isinstance(inc_data, dict) or name not in DEFAULT_PROVIDERS_CONFIG["providers"]:
                    continue
                target = curr_providers.setdefault(name, {})

                if "api_key" in inc_data:
                    raw_key = str(inc_data["api_key"]).strip()
                    if raw_key and raw_key != "••••••••":
                        target["api_key"] = raw_key
                    elif not raw_key and "api_key" in target and inc_data.get("clear_api_key"):
                        target["api_key"] = ""

                if validate_models:
                    if name == "gemini":
                        if "model" in inc_data and needs_gem_model:
                            gem_key_override = None
                            if "api_key" in inc_data:
                                raw_k = str(inc_data.get("api_key") or "").strip()
                                if raw_k and "••" not in raw_k:
                                    gem_key_override = raw_k
                            gem_disc_check = _get_disc(gem_key_override)
                            req_model = str(inc_data["model"]).strip()
                            curr_model = str(target.get("model") or "").strip()
                            allowed_gem = _allowed_gemini_models(
                                gem_disc_check,
                                extra={curr_model} if curr_model else None,
                            )
                            if req_model not in allowed_gem and not (
                                gem_disc_check.get("source") == "default"
                                and is_valid_gemini_generation_model_id(req_model)
                            ):
                                _validate_provider_model("gemini", "모델", req_model, allowed_gem)
                        if "embed_task_type" in inc_data:
                            _validate_provider_model("gemini", "임베딩 task_type", str(inc_data["embed_task_type"]).strip(), set(ALLOWED_EMBED_TASK_TYPES))
                    if name == "stt" and "model" in inc_data and needs_stt_model:
                        req_stt = str(inc_data["model"]).strip()
                        curr_stt = str(target.get("model") or "").strip()
                        stt_disc = _get_disc()
                        allowed_stt = list(stt_disc.get("stt_models") or STT_MODELS)
                        if curr_stt and curr_stt not in allowed_stt:
                            allowed_stt.append(curr_stt)
                        if not req_stt:
                            pass
                        elif is_supported_stt_model(req_stt, extra_allowed=allowed_stt) or req_stt == curr_stt:
                            pass
                        elif stt_disc.get("source") == "default" and is_gemini_transcribe_model_id(req_stt):
                            pass
                        else:
                            _validate_provider_model("stt", "모델", req_stt, set(allowed_stt))

                for k, v in inc_data.items():
                    # "embed_model" is ignored: the embedding model is fixed (EMD1).
                    if k in (
                        "api_key",
                        "has_api_key",
                        "clear_api_key",
                        "available_models",
                        "available_base_models",
                        "models_source",
                        "models_error",
                        "model_discovery",
                        "embed_model",
                    ):
                        continue
                    if name == "jev" and k in RETIRED_JEV_KEYS:
                        continue
                    target[k] = v

                if name == "gemini" and "model" in inc_data:
                    _, inferred_gem_effort = split_gemini_model_and_effort(str(inc_data["model"]))
                    if inferred_gem_effort:
                        target["effort"] = inferred_gem_effort

        if "feature_routing" in payload and isinstance(payload["feature_routing"], dict):
            curr_routing = self._normalize_feature_routing(merged.get("feature_routing"))
            for slot, raw_slot in payload["feature_routing"].items():
                if slot not in FEATURE_SLOTS:
                    raise ValueError(f"지원되지 않는 feature_routing 슬롯입니다: '{slot}'")
                # The slot "embed" has no route (EMD1): a request for it is ignored.
                if slot == "embed":
                    continue
                if not isinstance(raw_slot, dict):
                    raise ValueError(f"feature_routing['{slot}'] 값은 객체여야 합니다.")
                prov = str(raw_slot.get("provider") or curr_routing[slot].get("provider") or "inherit").strip().lower()
                if prov not in ALLOWED_ROUTE_PROVIDERS:
                    raise ValueError(f"feature_routing['{slot}'] 프로바이더 '{prov}'는 지원되지 않습니다.")
                model = str(raw_slot.get("model") if "model" in raw_slot else curr_routing[slot].get("model", "")).strip()
                effort = str(raw_slot.get("effort") if "effort" in raw_slot else curr_routing[slot].get("effort", "")).strip().lower()
                if validate_models and model and needs_routing_model:
                    eff_prov = merged.get("active_provider", "mock") if prov == "inherit" else prov
                    if eff_prov == "gemini":
                        gem_disc_slot = _get_disc()
                        curr_slot_model = str(curr_routing[slot].get("model") or "").strip()
                        allowed_slot = _allowed_gemini_models(
                            gem_disc_slot,
                            extra={curr_slot_model} if curr_slot_model else None,
                        )
                        if model not in allowed_slot and not (
                            gem_disc_slot.get("source") == "default"
                            and is_valid_gemini_generation_model_id(model)
                        ):
                            _validate_provider_model("gemini", f"{slot} 모델", model, allowed_slot)
                        _, slot_gem_effort = split_gemini_model_and_effort(model)
                        if slot_gem_effort:
                            effort = slot_gem_effort
                curr_routing[slot] = {"provider": prov, "model": model, "effort": effort}
            merged["feature_routing"] = curr_routing

        return merged

    def _evaluate_capabilities(self, cfg: dict[str, Any], *, live: bool = False) -> dict[str, Any]:
        """Evaluate runtime capabilities, feature support, and UI/save lock status per provider."""
        providers = cfg.get("providers", {})
        gemini = providers.get("gemini", {})
        stt = providers.get("stt", {})
        active = str(cfg.get("active_provider") or "mock").strip().lower()
        in_container = is_running_in_container()

        gem_key = str(gemini.get("api_key") or "").strip()
        gem_has_key = bool(gem_key)
        gem_model = str(gemini.get("model") or "").strip()
        gem_disc = discover_gemini_models(gem_key, force_refresh=live, cache_dir=self.data_dir)
        gem_model_ids = _allowed_gemini_models(gem_disc)

        # Google AI Studio (Gemini) capability evaluation
        gem_lock: str | None = None
        gem_live_ok: bool | None = None
        if not gem_has_key:
            gem_lock = "Google AI Studio API Key가 설정되지 않아 활성화할 수 없습니다."
        elif gem_model not in gem_model_ids and not (
            gem_disc.get("source") == "default" and is_valid_gemini_generation_model_id(gem_model)
        ):
            gem_lock = f"선택한 Google AI Studio 모델('{gem_model}')이 지원 목록에 없습니다."
        elif live:
            ok, _tok, err = _probe_gemini_model(gem_key, gem_model)
            gem_live_ok = ok
            if not ok:
                gem_lock = f"Google AI Studio 모델('{gem_model}') 실행 확인 실패: {err}"

        provider_caps: dict[str, dict[str, Any]] = {
            "gemini": {
                "selectable": gem_lock is None,
                "locked_reason": gem_lock,
                "live_checked": gem_live_ok is not None,
                "features": {"extract": True, "research": True, "embedding": True, "stt_vlm": True},
                "models_source": gem_disc["source"],
                "models_error": gem_disc.get("error"),
                "model_discovery": _model_discovery_meta(gem_disc),
                "available_models": gem_disc["models"],
                "available_base_models": gem_disc["base_models"],
                "stt_models": gem_disc["stt_models"],
            },
            "mock": {
                "selectable": True,
                "locked_reason": None,
                "features": {"extract": False, "research": False, "embedding": False, "stt_vlm": False},
                "advisory": "가상 테스트 프로바이더입니다. 실제 AI 추출·초록·임베딩을 수행하지 않습니다.",
            },
        }

        lock_reasons: list[str] = []
        active_cap = provider_caps.get(active)
        if active_cap is None:
            lock_reasons.append(f"알 수 없는 active_provider: '{active}'")
        elif not active_cap["selectable"] and active_cap.get("locked_reason"):
            lock_reasons.append(active_cap["locked_reason"])

        warnings: list[str] = []
        if active == "mock":
            warnings.append(provider_caps["mock"]["advisory"])

        stt_enabled = stt.get("enabled", True) is not False
        stt_prov = "gemini"
        stt_ready = (not stt_enabled) or gem_has_key
        if stt_enabled and not gem_has_key:
            warnings.append("STT가 Google AI Studio로 설정되어 있으나 API Key가 없어 음성 전사가 동작하지 않습니다.")

        jev_cfg = providers.get("jev", {})
        return {
            "active_provider": active,
            "in_container": in_container,
            "can_save": len(lock_reasons) == 0,
            "lock_reasons": lock_reasons,
            "warnings": warnings,
            "stt": {"enabled": stt_enabled, "provider": stt_prov, "ready": stt_ready},
            "jev": {
                "enabled": bool(jev_cfg.get("enabled", False)),
                "role": "shadow",
            },
            "providers": provider_caps,
        }

    def check_capabilities(self, candidate: dict[str, Any] | None = None, *, live: bool = False) -> dict[str, Any]:
        """Evaluate capability and lock state for a stored or unsaved candidate configuration."""
        base = self.get_config()
        merged = self._merge_payload(base, candidate, validate_models=False) if candidate else base
        return self._evaluate_capabilities(merged, live=live)

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate candidate provider settings against runtime capabilities, persist, and return sanitized config."""
        current = self.get_config()
        merged = self._merge_payload(current, payload, validate_models=True)
        # Only a change of the main provider checks it: a save of another part (a model, STT, the key removal) does not stop at a main provider without a key. The status view of /admin/providers shows that state.
        if "active_provider" in payload:
            caps = self._evaluate_capabilities(merged)
            act = merged.get("active_provider", "mock")
            act_cap = caps["providers"].get(act, {})
            if not act_cap.get("selectable", False):
                raise ValueError(act_cap.get("locked_reason") or f"프로바이더 '{act}'는 현재 환경에서 활성화할 수 없습니다.")

        self.save_config(merged)
        return self.get_sanitized_config()

    def get_settings_dict(self) -> dict[str, Any]:
        """Pydantic Settings 소스에서 주입할 수 있는 필드 딕셔너리를 생성한다."""
        cfg = self.get_config()
        providers = cfg.get("providers", {})
        gemini = providers.get("gemini", {})
        jev = providers.get("jev", {})
        stt = providers.get("stt", {})

        out: dict[str, Any] = {
            "provider": cfg.get("active_provider", "mock"),
        }

        # Gemini
        if gemini.get("api_key"):
            out["gemini_api_key"] = gemini["api_key"]
        if gemini.get("model"):
            out["gemini_model"] = gemini["model"]
        if gemini.get("effort"):
            out["gemini_effort"] = gemini["effort"]
        if gemini.get("embed_task_type"):
            out["embed_task_type"] = str(gemini["embed_task_type"])
        if gemini.get("min_interval") is not None:
            out["gemini_min_interval"] = float(gemini["min_interval"])
        if gemini.get("max_retries") is not None:
            out["gemini_max_retries"] = int(gemini["max_retries"])

        # Jev
        if jev.get("enabled") is not None:
            out["enable_jev"] = bool(jev["enabled"])
        if jev.get("api_key") is not None:
            out["jev_api_key"] = jev["api_key"]
        if jev.get("base_url"):
            out["jev_base_url"] = jev["base_url"]
        if jev.get("timeout") is not None:
            out["jev_timeout"] = float(jev["timeout"])
        if jev.get("model"):
            out["jev_model"] = jev["model"]

        out["feature_routing"] = self._normalize_feature_routing(cfg.get("feature_routing"))

        # STT
        if stt.get("enabled") is not None:
            out["enable_video_transcription"] = bool(stt["enabled"])
        if stt.get("model") is not None:
            out["stt_model"] = stt["model"]
        if stt.get("language"):
            out["stt_language"] = stt["language"]
        if stt.get("timeout") is not None:
            out["stt_timeout"] = float(stt["timeout"])

        return out

    def migrate_from_env_if_needed(self, force: bool = False) -> bool:
        """기존 환경변수(.env / .env.dev 및 os.environ)의 프로바이더 설정을 providers.json으로 마이그레이션한다.

        마이그레이션 완료 후 .env 파일의 해당 변수들을 주석처리한다.
        """
        needs_migration = not self.registry_path.is_file() or force
        if not needs_migration:
            # providers.json 파일이 이미 존재하더라도 .env에 남아 있는 미주석 환경변수를 정리
            for f in self._env_files:
                comment_out_env_file(f, MIGRATED_ENV_VARS)
            return False

        # 환경변수 값 수집 (os.environ 우선, 그다음 .env.dev, .env)
        collected: dict[str, str] = {}
        for f in reversed(self._env_files):
            collected.update(_parse_env_file_values(f))
        for k in MIGRATED_ENV_VARS:
            v = os.environ.get(k)
            if v is not None and v != "":
                collected[k] = v

        cfg = copy.deepcopy(DEFAULT_PROVIDERS_CONFIG)
        provs = cfg["providers"]

        # Active provider
        if "CLAIRE_PROVIDER" in collected and collected["CLAIRE_PROVIDER"].strip():
            raw_prov = collected["CLAIRE_PROVIDER"].strip().lower()
            if raw_prov in SUPPORTED_ACTIVE_PROVIDERS:
                cfg["active_provider"] = raw_prov

        # Gemini
        if "GEMINI_API_KEY" in collected:
            provs["gemini"]["api_key"] = collected["GEMINI_API_KEY"].strip()
        if "CLAIRE_GEMINI_MODEL" in collected and collected["CLAIRE_GEMINI_MODEL"].strip():
            provs["gemini"]["model"] = collected["CLAIRE_GEMINI_MODEL"].strip()
        if "CLAIRE_GEMINI_EFFORT" in collected and collected["CLAIRE_GEMINI_EFFORT"].strip():
            provs["gemini"]["effort"] = collected["CLAIRE_GEMINI_EFFORT"].strip()
        if "CLAIRE_GEMINI_MIN_INTERVAL" in collected:
            try:
                provs["gemini"]["min_interval"] = float(collected["CLAIRE_GEMINI_MIN_INTERVAL"])
            except ValueError:
                pass
        if "CLAIRE_GEMINI_MAX_RETRIES" in collected:
            try:
                provs["gemini"]["max_retries"] = int(collected["CLAIRE_GEMINI_MAX_RETRIES"])
            except ValueError:
                pass

        # Jev
        if "CLAIRE_ENABLE_JEV" in collected:
            provs["jev"]["enabled"] = collected["CLAIRE_ENABLE_JEV"].strip().lower() in ("1", "true", "yes", "on")
        if "CLAIRE_JEV_API_KEY" in collected:
            provs["jev"]["api_key"] = collected["CLAIRE_JEV_API_KEY"].strip()
        if "CLAIRE_JEV_BASE_URL" in collected and collected["CLAIRE_JEV_BASE_URL"].strip():
            provs["jev"]["base_url"] = collected["CLAIRE_JEV_BASE_URL"].strip()
        if "CLAIRE_JEV_TIMEOUT" in collected:
            try:
                provs["jev"]["timeout"] = float(collected["CLAIRE_JEV_TIMEOUT"])
            except ValueError:
                pass
        if "CLAIRE_JEV_MODEL" in collected and collected["CLAIRE_JEV_MODEL"].strip():
            provs["jev"]["model"] = collected["CLAIRE_JEV_MODEL"].strip()

        # STT
        if "CLAIRE_ENABLE_VIDEO_TRANSCRIPTION" in collected:
            provs["stt"]["enabled"] = collected["CLAIRE_ENABLE_VIDEO_TRANSCRIPTION"].strip().lower() in (
                "1", "true", "yes", "on"
            )
        if "CLAIRE_STT_MODEL" in collected:
            provs["stt"]["model"] = collected["CLAIRE_STT_MODEL"].strip()
        if "CLAIRE_STT_LANGUAGE" in collected and collected["CLAIRE_STT_LANGUAGE"].strip():
            # Before providers.json version 2, "ko" meant automatic detection: it becomes "auto".
            env_lang = collected["CLAIRE_STT_LANGUAGE"].strip()
            provs["stt"]["language"] = "auto" if env_lang.lower() == "ko" else env_lang
        if "CLAIRE_STT_TIMEOUT" in collected:
            try:
                provs["stt"]["timeout"] = float(collected["CLAIRE_STT_TIMEOUT"])
            except ValueError:
                pass

        # 파일 저장
        self.save_config(cfg)
        log.info("Migrated provider settings to %s", self.registry_path)

        # env 파일의 해당 변수들을 주석처리
        for f in self._env_files:
            comment_out_env_file(f, MIGRATED_ENV_VARS)

        return True

    def get_models_catalog(self, *, force_refresh: bool = False) -> dict[str, Any]:
        """Return discovered Gemini generation models, STT models, and fixed embedding model."""
        cfg = self.get_config()
        gem_key = str(cfg.get("providers", {}).get("gemini", {}).get("api_key") or "").strip()
        disc = discover_gemini_models(gem_key, force_refresh=force_refresh, cache_dir=self.data_dir)
        return {
            "ok": True,
            "gemini": {
                "models": disc["models"],
                "base_models": disc["base_models"],
                "source": disc["source"],
                "cached_at": disc["cached_at"],
                "ttl_seconds": disc["ttl_seconds"],
                "stale": disc["stale"],
                "error": disc["error"],
            },
            "stt": {"models": disc["stt_models"]},
            "embed_model": EMBED_MODEL,
        }

    def test_connection(
        self, provider_name: str, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """선택한 프로바이더의 연결 상태를 테스트한다."""
        p_name = provider_name.strip().lower()
        cfg = self.get_config()
        provs = cfg.get("providers", {})
        override = config or {}

        if p_name == "mock":
            return {
                "ok": True,
                "provider": "mock",
                "message": "Mock 프로바이더가 활성화되어 있습니다 (외부 네트워크 호출 없음).",
            }

        if p_name == "gemini":
            gem_cfg = provs.get("gemini", {})
            api_key = override.get("api_key") or gem_cfg.get("api_key") or ""
            if api_key == "••••••••":
                api_key = gem_cfg.get("api_key", "")
            if not api_key:
                return {
                    "ok": False,
                    "provider": "gemini",
                    "error": "Google AI Studio API 키가 입력되지 않았습니다.",
                }
            model_name = override.get("model") or gem_cfg.get("model") or "gemini-3.8-flash-medium"
            disc = discover_gemini_models(api_key, force_refresh=True, cache_dir=self.data_dir)
            ok, total_tokens, err = _probe_gemini_model(api_key, model_name)
            details = {
                "total_tokens": total_tokens,
                "models": disc["models"],
                "base_models": disc["base_models"],
                "stt_models": disc["stt_models"],
                "models_source": disc["source"],
                "models_error": disc.get("error"),
                "model_discovery": _model_discovery_meta(disc),
            }
            if ok:
                return {
                    "ok": True,
                    "provider": "gemini",
                    "message": f"Google AI Studio API 확인 성공 (모델: {model_name}, 조회 모델 {len(disc['models'])}개)",
                    "details": details,
                }
            return {
                "ok": False,
                "provider": "gemini",
                "error": f"Google AI Studio API 연결 실패: {err}",
                "details": {
                    "models": disc["models"],
                    "base_models": disc["base_models"],
                    "stt_models": disc["stt_models"],
                    "models_source": disc["source"],
                    "models_error": disc.get("error"),
                    "model_discovery": _model_discovery_meta(disc),
                },
            }

        return {
            "ok": False,
            "provider": p_name,
            "error": f"테스트를 지원하지 않는 프로바이더입니다: '{p_name}'",
        }


_PROVIDER_MANAGERS: dict[str, ProviderManager] = {}


def get_provider_manager(
    data_dir: str | Path | None = None,
    *,
    auto_migrate: bool = True,
    env_files: list[Path] | None = None,
) -> ProviderManager:
    """ProviderManager 싱글톤 인스턴스 팩토리."""
    key = str(Path(data_dir).resolve()) if data_dir is not None else "default"
    if key not in _PROVIDER_MANAGERS:
        _PROVIDER_MANAGERS[key] = ProviderManager(
            data_dir=data_dir,
            auto_migrate=auto_migrate,
            env_files=env_files,
        )
    return _PROVIDER_MANAGERS[key]
