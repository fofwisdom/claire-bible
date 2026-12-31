"""Gemini provider — structured 추출 + 임베딩 (Interactions API 기반).

provider.py 의 ExtractionResult 계약(= mock 이 내는 구조)을 그대로 채운다. google-genai 의 interactions API (response_format) 로 구조화 출력을 강제한다.

rate limit(429)/서버오류(5xx) 보호: 모든 호출은 _call() 을 거쳐 자격(credential_key) 단위 throttle(min_interval) + 지수 백오프 재시도를 받는다.
한 계정 키의 throttle·백오프가 관리자나 다른 계정의 호출을 막지 않는다(설계 §10.2, S10).
"""

from __future__ import annotations

from collections.abc import Sequence
import json
import math
import re
import threading
import time as _time
from typing import Any

from ..ontology.base import Document
from ..ontology.registry import ontology_prompt_block
from .document_merge_engine import (
    DocumentMergeJudgement,
    build_document_merge_prompt,
    record_last_judge_usage,
)
from .prompts import (
    _MERGED_DETAIL_MIN_CHARS,
    ABSTRACT_MAX_CHARS,
    PROMPT_VERSION,
    WORLDVIEW_JUDGE_PROMPT_VERSION,
    Worldview,
    classify_watch_prompt,
    clean_plain_summary,
    condense_summary_prompt,
    extract_fallback_prompt,
    extract_system_prompt,
    is_preface_summary,
    judge_gate_prompt,
    judge_relationship_prompt,
    judge_same_entity_prompt,
    judge_worldview_prompt,
    render_detail_prompt,
    research_prompt,
    select_followups_prompt,
    summarize_document_prompt,
    summarize_search_prompt,
    watch_prompt_body,
)
from .prompts import (
    doc_to_prompt as _doc_to_prompt,
)
from .prompts import (
    images_block as _images_block,
)
from .provider import (
    ExtractionResult,
    FollowSelection,
    MergeCandidate,
    PluginSecurityReview,
    RelationCandidate,
    RelationJudgement,
    ResearchJudgement,
    WatchClassification,
    WorldviewJudgement,
    WorldviewJudgementRequest,
    build_plugin_review_prompt,
    emit_progress,
    parse_worldview_judgement,
    plugin_security_review_json_schema,
    worldview_judgement_json_schema,
)

class _CallState:
    """한 자격(credential_key)의 호출 직렬화 락과 마지막 호출 시각."""

    __slots__ = ("lock", "last")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.last = [0.0]


_CALL_STATES_LOCK = threading.Lock()
_CALL_STATES: dict[str, _CallState] = {}


def _call_state(credential_key: str) -> _CallState:
    """credential_key("admin"·"byok:<fingerprint>"·"tier")별 throttle 상태. 처음 보는 키는 새로 만든다."""
    key = credential_key or "admin"
    with _CALL_STATES_LOCK:
        state = _CALL_STATES.get(key)
        if state is None:
            state = _CALL_STATES[key] = _CallState()
        return state


# 하위 호환 별칭: 관리자 자격의 throttle 상태(기존 프로세스 전역 상태와 같은 의미).
_CALL_LOCK = _call_state("admin").lock
_LAST_CALL = _call_state("admin").last
_RETRYABLE = (429, 500, 503)
_KEY_REJECTED_CODES = (401, 403)
_KEY_REJECTED_MARKERS = ("api key not valid", "api_key_invalid", "permission_denied", "unauthenticated", "api key expired", "invalid api key")

GEMINI_EMBED_DEFAULT_DIM = 3072
GEMINI_EMBED_MIN_INTERVAL = 0.2
GEMINI_EMBED_V1_CHAR_BUDGET = 8000
GEMINI_EMBED_V2_CHAR_BUDGET = 24000
RETIRED_GEMINI_EMBED_MODELS = frozenset({"gemini-embedding-2-preview", "embedding-2-preview", "text-embedding-004", "embedding-001", "embedding-gecko-001", "gemini-embedding-exp", "gemini-embedding-exp-03-07"})
_BATCH_SUCCEEDED_STATES = frozenset({"JOB_STATE_SUCCEEDED", "SUCCEEDED"})
_BATCH_FAILED_STATES = frozenset({"JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_CANCELLING", "JOB_STATE_EXPIRED", "FAILED", "CANCELLED", "EXPIRED"})


def classify_gemini_embed_model(model_name: str) -> str:
    """Return prompt format key ('v1_param' or 'v2_prompt') for an active Gemini embedding model, or fail closed."""
    clean = str(model_name or "").strip()
    if clean.startswith("models/"):
        clean = clean[len("models/"):]
    low = clean.lower()
    if not low or low in RETIRED_GEMINI_EMBED_MODELS or low.endswith("-preview") or low.startswith("text-embedding-"):
        raise ValueError(f"Unsupported or retired Gemini embedding model: {model_name!r}. Use 'gemini-embedding-2' or 'gemini-embedding-001'.")
    if low == "gemini-embedding-2":
        return "v2_prompt"
    if low == "gemini-embedding-001":
        return "v1_param"
    raise ValueError(f"Unsupported Gemini embedding model: {model_name!r}. Supported models: 'gemini-embedding-2', 'gemini-embedding-001'.")


def format_v2_embed_prompt(text: str, *, task_type: str | None = None, title: str | None = None) -> str:
    """Encode Gemini Embedding 2 task instruction and optional title into the prompt text."""
    body = text or " "
    tt = str(task_type or "").strip().upper()
    if tt == "RETRIEVAL_DOCUMENT":
        clean_title = str(title or "").strip() or "none"
        return f"title: {clean_title} | text: {body}"
    if tt == "RETRIEVAL_QUERY":
        return f"task: search result | query: {body}"
    if tt == "SEMANTIC_SIMILARITY":
        return f"task: sentence similarity | query: {body}"
    if tt == "CLASSIFICATION":
        return f"task: classification | query: {body}"
    if tt == "CLUSTERING":
        return f"task: clustering | query: {body}"
    return body


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return vec
    return [x / norm for x in vec]


def _is_key_rejection(err) -> bool:
    """키 자체가 거부되었는지(401/403, 잘못된·만료된 키). 멤버 컨텍스트에서는 재시도·폴백 없이 실패한다."""
    code = getattr(err, "code", None) or getattr(err, "status_code", None)
    if code in _KEY_REJECTED_CODES:
        return True
    msg = str(err).lower()
    return any(m in msg for m in _KEY_REJECTED_MARKERS)


def _safe_int(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _usage_tokens(resp) -> tuple[int, int]:
    """응답의 사용량 메타데이터 (입력, 출력) 토큰. Interactions(``usage``)와 generate_content(``usage_metadata``)를 본다. 없으면 0."""
    usage = getattr(resp, "usage", None)
    if usage is not None:
        tin = _safe_int(getattr(usage, "total_input_tokens", None))
        tout = _safe_int(getattr(usage, "total_output_tokens", None)) + _safe_int(
            getattr(usage, "total_thought_tokens", None)
        )
        if tin or tout:
            return tin, tout
    meta = getattr(resp, "usage_metadata", None)
    if meta is not None:
        tin = _safe_int(getattr(meta, "prompt_token_count", None))
        tout = _safe_int(getattr(meta, "candidates_token_count", None)) + _safe_int(
            getattr(meta, "thoughts_token_count", None)
        )
        return tin, tout
    return 0, 0


def _scrub_exception_inplace(err: BaseException, extra: tuple[str, ...] = ()) -> BaseException:
    """예외의 메시지(args)와 흔한 문자열 속성에서 비밀을 지운다. 예외 종류와 객체는 그대로 둔다(§11.3)."""
    from ..core.secret_scrub import scrub_text

    try:
        err.args = tuple(scrub_text(a, extra) if isinstance(a, str) else a for a in err.args)
        for attr in ("message", "details"):
            value = getattr(err, attr, None)
            if value is None:
                continue
            text = str(value)
            cleaned = scrub_text(text, extra)
            if cleaned != text:
                setattr(err, attr, cleaned)
    except Exception:  # noqa: BLE001 — 지우기 실패가 원래 오류를 가리지 않게
        pass
    return err


def _member_error(err: BaseException, extra: tuple[str, ...] = ()):
    """멤버 컨텍스트에서 키 거부·할당량 소진을 ``ProviderKeyRejected``로 바꾼다. 해당 없으면 None(폴백하지 않는다, C2)."""
    from ..accounts.provider_policy import ProviderKeyRejected
    from ..core.secret_scrub import scrub_text

    if _is_key_rejection(err):
        return ProviderKeyRejected(
            f"provider key was rejected: {scrub_text(err, extra)}",
            remedy="/me에서 API 키를 확인하고 다시 등록한다.",
        )
    if _is_retryable(err) and _is_daily_quota(err):
        return ProviderKeyRejected(
            f"provider key quota is exhausted: {scrub_text(err, extra)}",
            remedy="프로바이더 콘솔에서 할당량·결제를 확인한 뒤 다시 적재한다.",
        )
    return None


def _is_policy_error(err) -> bool:
    from ..accounts.provider_policy import ProviderPolicyError

    return isinstance(err, ProviderPolicyError)


def _retry_delay_from_error(err) -> float | None:
    """에러 메시지에서 권장 retry 지연(초)을 best-effort 로 추출."""
    m = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+(?:\.\d+)?)s", str(err))
    return float(m.group(1)) if m else None


def _is_retryable(err) -> bool:
    """429/5xx 류 일시적 오류인지 판정(라이브러리 비의존, duck-typed)."""
    code = getattr(err, "code", None) or getattr(err, "status_code", None)
    if code in _RETRYABLE:
        return True
    msg = str(err)
    return any(s in msg for s in ("429", "RESOURCE_EXHAUSTED", "503", "500",
                                  "UNAVAILABLE", "rate limit"))


# 짧은 백오프로 안 풀리는(=지금 재시도 무의미한) 429 신호. 분당 rate limit 과 구분.
#  - daily quota 소진: perday/daily
#  - 결제/크레딧 소진: credits depleted / billing / prepayment (실제 관측, 2026-06-09)
_DAILY_MARKERS = ("perday", "per day", "per-day", "daily limit", "daily quota",
                  "credit", "depleted", "billing", "prepayment")
_DAILY_RETRY_THRESHOLD = 120.0  # retryDelay 가 이 이상이면 분당 rate 가 아니라 장기 소진


def _is_daily_quota(err) -> bool:
    """장기 소진(일일 quota/결제 크레딧)이라 지금 재시도가 무의미한지. 분당 rate 와 구분.

    보수적: 마커 또는 비정상적으로 큰 retryDelay 일 때만 True. 못 잡으면 기존대로 재시도 (false-open 최소화 — 오판해 fail-fast 해도 recover-loop 가 긴 호라이즌에 회복).
    """
    msg = str(err).lower()
    if any(m in msg for m in _DAILY_MARKERS):
        return True
    d = _retry_delay_from_error(err)
    return d is not None and d >= _DAILY_RETRY_THRESHOLD


def _extract_output_text(interaction) -> str:
    """Interactions 응답에서 출력 텍스트를 방어적으로 추출."""
    if interaction is None:
        return ""
    if isinstance(interaction, str):
        return interaction
    out = getattr(interaction, "output_text", None)
    if isinstance(out, str) and out:
        return out
    outputs = getattr(interaction, "outputs", None)
    if outputs and len(outputs) > 0:
        last = outputs[-1]
        t = getattr(last, "text", None) or (last.get("text") if isinstance(last, dict) else None)
        if isinstance(t, str) and t:
            return t
    t = getattr(interaction, "text", None)
    if isinstance(t, str):
        return t
    return str(interaction)


def _extract_sources(interaction) -> list[dict]:
    """Interactions 응답에서 grounding 출처 목록을 방어적으로 추출."""
    sources: list[dict] = []
    seen_urls: set[str] = set()

    for step in getattr(interaction, "steps", []) or []:
        for block in getattr(step, "content", []) or []:
            annotations = getattr(block, "annotations", None) or []
            for ann in annotations:
                url = getattr(ann, "url", None) or (ann.get("url") if isinstance(ann, dict) else None)
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    title = getattr(ann, "title", "") or (ann.get("title", "") if isinstance(ann, dict) else "") or ""
                    sources.append({"title": title, "url": url})

    if sources:
        return sources

    # Legacy / GenerateContent candidates grounding_metadata fallback
    try:
        candidates = getattr(interaction, "candidates", None) or []
        if candidates:
            gm = getattr(candidates[0], "grounding_metadata", None)
            for ch in (getattr(gm, "grounding_chunks", None) or []):
                web = getattr(ch, "web", None)
                if web and getattr(web, "uri", None):
                    uri = web.uri
                    if uri not in seen_urls:
                        seen_urls.add(uri)
                        sources.append({"title": getattr(web, "title", "") or "", "url": uri})
    except Exception:  # noqa: BLE001
        pass

    return sources


class GeminiProvider:
    name = "gemini"
    # 계정 컨텍스트(provider_policy.ProviderContext). None이면 관리자·레거시 경로.
    provider_context = None
    # throttle·백오프 분리 단위(설계 §10.2). 관리자는 "admin".
    credential_key = "admin"
    # 멤버 컨텍스트의 예산 훅(provider_policy.UsageHooks). 붙이는 쪽은 L4-a2(server_tier.usage_hooks_for).
    usage_hooks = None
    _api_key = ""

    def __init__(self, settings):
        from google import genai

        from ..accounts.provider_policy import ProviderNotConfigured, context_of

        ctx = context_of(settings)
        api_key = settings.gemini_api_key
        if ctx is not None:
            self.provider_context = ctx
            self.credential_key = ctx.credential_key or "admin"
            if not ctx.is_admin:
                # 멤버는 컨텍스트 키만 쓴다. 관리자 키가 섞일 여지를 두지 않는다.
                api_key = ctx.api_key
                if not api_key:
                    raise ProviderNotConfigured(
                        "gemini: no API key for this account",
                        remedy="/me에서 API 키를 등록하거나 관리자에게 서버 등급을 요청한다.",
                    )
                from ..core.secret_scrub import register_secret

                register_secret(api_key)
        self._api_key = api_key or ""
        self._genai = genai
        self.settings = settings
        self.client = genai.Client(api_key=api_key)
        self.model = settings.gemini_model
        self.effort = getattr(settings, "gemini_effort", "medium")
        self.embed_model = settings.gemini_embed_model
        self.min_interval = settings.gemini_min_interval
        cfg_embed_interval = getattr(settings, "gemini_embed_min_interval", None)
        self.embed_min_interval = float(cfg_embed_interval) if cfg_embed_interval is not None else min(float(self.min_interval), GEMINI_EMBED_MIN_INTERVAL)
        self.max_retries = settings.gemini_max_retries

    def _api_model(self) -> str:
        from ..accounts.provider_policy import split_gemini_model_and_effort

        api_model, _ = split_gemini_model_and_effort(self.model)
        return api_model or self.model

    def _embedded_effort(self) -> str | None:
        from ..accounts.provider_policy import split_gemini_model_and_effort

        _, fixed_effort = split_gemini_model_and_effort(self.model)
        return fixed_effort

    def _task_generation_config(self, base_cfg: dict | None = None) -> dict | None:
        if self._embedded_effort() is not None:
            return self._build_generation_config(extra=base_cfg)
        return base_cfg

    def _build_generation_config(
        self, extra: dict | None = None, effort: str | None = None
    ) -> dict:
        """Make the ``generation_config`` of an interactions call.

        The interactions API takes the reasoning level as ``thinking_level`` directly in ``generation_config`` (lowercase: minimal, low, medium, high). It has no ``thinking_config`` and no token budget: a numeric budget or ``none`` is an error before the call.
        """
        from ..accounts.provider_policy import clamp_effort, split_gemini_model_and_effort, supported_efforts_for

        cfg: dict = {"temperature": 0.2}
        if extra:
            cfg.update(extra)
        api_model, fixed_effort = split_gemini_model_and_effort(self.model)
        eff = fixed_effort if fixed_effort is not None else str(effort or getattr(self, "effort", "") or "").strip().lower()
        ctx = getattr(self, "provider_context", None)
        if ctx is not None:
            eff = str(clamp_effort(ctx, eff) or "").strip().lower()
        if not eff:
            return cfg
        supported = supported_efforts_for("gemini", api_model)
        if eff in supported and eff in ("minimal", "low", "medium", "high"):
            cfg["thinking_level"] = eff
            return cfg
        if eff.lstrip("-").isdigit() or eff in ("none", "off"):
            raise ValueError(f"Unsupported effort '{eff}' for Gemini model '{self.model}': the Gemini interactions API has no thinking budget. Supported options: {', '.join(supported)}")
        raise ValueError(f"Unsupported effort '{eff}' for Gemini model '{self.model}'. Supported options: {', '.join(supported)}")

    def _embed_min_interval(self) -> float:
        explicit = getattr(self, "embed_min_interval", None)
        if explicit is not None:
            return max(0.0, float(explicit))
        return max(0.0, min(float(getattr(self, "min_interval", 0.0)), GEMINI_EMBED_MIN_INTERVAL))

    def _throttle(self, *, bucket: str | None = None, min_interval: float | None = None) -> None:
        """호출 간 최소 간격 보장(RPM 보호). 자격(credential_key)·버킷별 락으로 같은 키의 같은 버킷 호출만 직렬화한다."""
        base_key = getattr(self, "credential_key", "admin") or "admin"
        state_key = f"{base_key}:{bucket}" if bucket else base_key
        interval = self.min_interval if min_interval is None else min_interval
        state = _call_state(state_key)
        with state.lock:
            wait = interval - (_time.monotonic() - state.last[0])
            if wait > 1.0:
                emit_progress(f"RPM 보호 대기 {wait:.0f}s (호출 간격 조절)")
            if wait > 0:
                _time.sleep(wait)
            state.last[0] = _time.monotonic()

    def _is_member(self) -> bool:
        ctx = getattr(self, "provider_context", None)
        return ctx is not None and not ctx.is_admin

    def _scrub_extra(self) -> tuple[str, ...]:
        key = getattr(self, "_api_key", "") or ""
        return (key,) if key else ()

    def _call(self, fn, *, bucket: str | None = None, min_interval: float | None = None):
        """throttle + 429/5xx 지수 백오프 재시도로 Gemini 호출을 감싼다.

        ``usage_hooks``가 있으면 시도마다 ``before_call()``(예산 없으면 ``ProviderBudgetExceeded``), 성공 뒤 ``after_call(입력, 출력)``.
        예외 메시지는 비밀을 지운 뒤 다시 낸다. 멤버 컨텍스트의 키 거부·할당량 소진은 ``ProviderKeyRejected``(폴백 없음).
        """
        from ..accounts.provider_policy import ProviderPolicyError

        hooks = getattr(self, "usage_hooks", None)
        member = self._is_member()
        extra = self._scrub_extra()
        last = None
        for attempt in range(self.max_retries + 1):
            if hooks is not None:
                hooks.before_call()
            if bucket is None and min_interval is None:
                self._throttle()
            else:
                self._throttle(bucket=bucket, min_interval=min_interval)
            try:
                resp = fn()
            except ProviderPolicyError:
                raise
            except Exception as e:
                _scrub_exception_inplace(e, extra)
                if member:
                    rejected = _member_error(e, extra)
                    if rejected is not None:
                        raise rejected from None
                if not _is_retryable(e) or attempt == self.max_retries:
                    raise
                # circuit breaker(프로세스-로컬, 무상태): 일일 quota 소진은 짧은 백오프로
                # 안 풀리므로 max_retries×60s 를 태우지 않고 즉시 raise → raw_inbox error →
                # recover-loop 가 지수백오프(300s~)로 회복 담당.
                if _is_daily_quota(e):
                    emit_progress("일일 quota 소진 감지 — 중단(자동복구 루프가 처리)")
                    raise
                last = e
                delay = _retry_delay_from_error(e) or (2.0 ** attempt) * 3.0
                delay = min(delay, 60.0)
                emit_progress(f"rate limit/서버오류 — {delay:.0f}s 후 재시도 "
                              f"({attempt + 1}/{self.max_retries})")
                _time.sleep(delay)
                continue
            if hooks is not None:
                hooks.after_call(*_usage_tokens(resp))
            return resp
        if last:
            raise last
        raise RuntimeError("unreachable")

    def extract(
        self,
        doc: Document,
        ontology_block: str | None = None,
        *,
        effort: str | None = None,
        reference_lexicon: str = "",
    ) -> ExtractionResult:
        block = ontology_block or ontology_prompt_block()
        sys = extract_system_prompt(block, reference_lexicon=reference_lexicon)
        body = _doc_to_prompt(doc)

        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": ExtractionResult.extraction_json_schema(),
        }
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=body,
            system_instruction=sys,
            response_format=response_format,
            generation_config=self._build_generation_config(effort=effort),
            store=False,
        ))
        raw_text = _extract_output_text(interaction)
        result = _coerce(raw_text)
        result.raw_response = raw_text
        result.model = self.model
        result.prompt_version = PROMPT_VERSION
        return result

    def _resolve_embed_settings(self) -> Any:
        settings = getattr(self, "settings", None)
        if settings is None:
            from ..core.config import get_settings

            settings = get_settings()
        return settings

    def _prepare_embed_payload(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> tuple[str, str, int, str, Any]:
        from google.genai import types

        target_model = str(model or getattr(self, "embed_model", "") or "").strip()
        if target_model.startswith("models/"):
            target_model = target_model[len("models/"):]
        prompt_fmt = classify_gemini_embed_model(target_model)
        dim = int(output_dimensionality or GEMINI_EMBED_DEFAULT_DIM)
        if dim <= 0:
            raise ValueError(f"output_dimensionality must be positive, got {dim}")
        settings = self._resolve_embed_settings()
        cfg_budget = int(getattr(settings, "embed_char_budget", GEMINI_EMBED_V1_CHAR_BUDGET) or GEMINI_EMBED_V1_CHAR_BUDGET)
        budget = max(cfg_budget, GEMINI_EMBED_V2_CHAR_BUDGET) if (prompt_fmt == "v2_prompt" and cfg_budget == GEMINI_EMBED_V1_CHAR_BUDGET) else cfg_budget
        clipped = (text or "")[:budget] or " "
        default_tt = getattr(settings, "embed_task_type", None) or "RETRIEVAL_DOCUMENT"
        tt = task_type if task_type is not None else default_tt
        if prompt_fmt == "v2_prompt":
            payload_text = format_v2_embed_prompt(clipped, task_type=tt, title=title)
            config = types.EmbedContentConfig(output_dimensionality=dim)
        else:
            payload_text = clipped
            embed_cfg_kwargs: dict[str, Any] = {"output_dimensionality": dim}
            if tt:
                embed_cfg_kwargs["task_type"] = tt
            if title and str(tt).upper() == "RETRIEVAL_DOCUMENT":
                embed_cfg_kwargs["title"] = title
            config = types.EmbedContentConfig(**embed_cfg_kwargs)
        return target_model, prompt_fmt, dim, payload_text, config

    def _finalize_embed_vector(self, values: Any, *, prompt_fmt: str, dim: int) -> list[float]:
        vec = [float(x) for x in values]
        if prompt_fmt == "v1_param" and dim != GEMINI_EMBED_DEFAULT_DIM:
            return _l2_normalize(vec)
        return vec

    def _prepare_batch_contents(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None) -> tuple[str, str, int, list[Any], Any]:
        from google.genai import types

        raw_model = str(model or getattr(self, "embed_model", "") or "").strip()
        if raw_model.startswith("models/"):
            raw_model = raw_model[len("models/"):]
        batch_prompt_fmt = classify_gemini_embed_model(raw_model)
        item_titles = [titles[idx] if titles is not None and idx < len(titles) else None for idx in range(len(items))]
        unique_titles = {t.strip() if isinstance(t, str) and t.strip() else None for t in item_titles}
        shared_v1_title = next(iter(unique_titles)) if len(unique_titles) == 1 else None

        contents: list[Any] = []
        target_model = raw_model
        prompt_fmt = batch_prompt_fmt
        dim = GEMINI_EMBED_DEFAULT_DIM
        config = None
        for idx, item in enumerate(items):
            item_title = shared_v1_title if batch_prompt_fmt == "v1_param" else item_titles[idx]
            target_model, prompt_fmt, dim, payload_text, config = self._prepare_embed_payload(item, task_type=task_type, title=item_title, model=model, output_dimensionality=output_dimensionality)
            contents.append(types.Content(parts=[types.Part.from_text(text=payload_text)]))
        return target_model, prompt_fmt, dim, contents, config

    def embed(self, text: str, *, task_type: str | None = None, title: str | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[float]:
        """Generate one text embedding with active Gemini model version routing and dimension normalization."""
        target_model, prompt_fmt, dim, payload_text, config = self._prepare_embed_payload(text, task_type=task_type, title=title, model=model, output_dimensionality=output_dimensionality)
        resp = self._call(lambda: self.client.models.embed_content(model=target_model, contents=payload_text, config=config), bucket="embed", min_interval=self._embed_min_interval())
        return self._finalize_embed_vector(resp.embeddings[0].values, prompt_fmt=prompt_fmt, dim=dim)

    def embed_many(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None) -> list[list[float]]:
        """Embed multiple texts as separate Content items so gemini-embedding-2 does not aggregate them."""
        if not items:
            return []
        target_model, prompt_fmt, dim, contents, config = self._prepare_batch_contents(items, task_type=task_type, titles=titles, model=model, output_dimensionality=output_dimensionality)
        resp = self._call(lambda: self.client.models.embed_content(model=target_model, contents=contents, config=config), bucket="embed", min_interval=self._embed_min_interval())
        return [self._finalize_embed_vector(emb.values, prompt_fmt=prompt_fmt, dim=dim) for emb in resp.embeddings]

    def embed_batch_job(self, items: list[str], *, task_type: str | None = None, titles: list[str | None] | None = None, model: str | None = None, output_dimensionality: int | None = None, poll_interval_s: float = 2.0, timeout_s: float = 600.0) -> list[list[float]]:
        """Submit an asynchronous Gemini Batch API embedding job and return ordered vectors."""
        if not items:
            return []
        from google.genai import types

        target_model, prompt_fmt, dim, contents, config = self._prepare_batch_contents(items, task_type=task_type, titles=titles, model=model, output_dimensionality=output_dimensionality)
        src = types.EmbeddingsBatchJobSource(inlined_requests=types.EmbedContentBatch(contents=contents, config=config))
        embed_interval = self._embed_min_interval()
        job = self._call(lambda: self.client.batches.create_embeddings(model=target_model, src=src), bucket="embed", min_interval=embed_interval)
        deadline = _time.monotonic() + float(timeout_s)
        while True:
            raw_state = getattr(job, "state", None)
            state_name = (getattr(raw_state, "name", None) or str(raw_state or "")).upper()
            if state_name in _BATCH_SUCCEEDED_STATES:
                break
            if state_name in _BATCH_FAILED_STATES:
                raise RuntimeError(f"Gemini embedding batch job {getattr(job, 'name', '<unknown>')} failed with state {state_name}")
            if _time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for Gemini embedding batch job {getattr(job, 'name', '<unknown>')}")
            _time.sleep(max(0.0, float(poll_interval_s)))
            job = self._call(lambda: self.client.batches.get(name=job.name), bucket="embed", min_interval=embed_interval)
        dest = getattr(job, "dest", None)
        responses = list(getattr(dest, "inlined_embed_content_responses", None) or [])
        out: list[list[float]] = []
        for entry in responses:
            err = getattr(entry, "error", None)
            if err is not None:
                raise RuntimeError(f"Batch item embedding error: {err}")
            resp = getattr(entry, "response", None)
            emb_obj = getattr(resp, "embedding", None)
            if emb_obj is None:
                embs = getattr(resp, "embeddings", None)
                emb_obj = embs[0] if embs else None
            if emb_obj is None or getattr(emb_obj, "values", None) is None:
                raise RuntimeError("Batch item embedding response contains no values")
            out.append(self._finalize_embed_vector(emb_obj.values, prompt_fmt=prompt_fmt, dim=dim))
        return out

    def summarize_search(self, query: str, context: str, *, worldview: Worldview | None) -> str:
        """검색된 컨텍스트만 사용해 질의에 답한다(인용 포함, 환각 억제, 문어체)."""
        prompt = summarize_search_prompt(query, context, worldview=worldview)
        kwargs: dict[str, Any] = {"model": self._api_model(), "input": prompt, "store": False}
        gen_cfg = self._task_generation_config()
        if gen_cfg is not None:
            kwargs["generation_config"] = gen_cfg
        interaction = self._call(lambda: self.client.interactions.create(**kwargs))
        return _extract_output_text(interaction).strip()

    def summarize_document(self, doc: Document, *, effort: str | None = None) -> str:
        """Generate a concise plain-text Korean executive summary for a document."""
        prompt = summarize_document_prompt(doc)
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            generation_config=self._build_generation_config(effort=effort),
            store=False,
        ))
        return clean_plain_summary(_extract_output_text(interaction).strip()).strip()

    def condense_summary(
        self,
        summary: str,
        *,
        max_chars: int = ABSTRACT_MAX_CHARS,
        effort: str | None = None,
    ) -> str:
        """Condense an overlong Korean abstract to plain text within max_chars."""
        if not (summary or "").strip():
            return ""
        prompt = condense_summary_prompt(summary, max_chars=max_chars)
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            generation_config=self._build_generation_config(effort=effort),
            store=False,
        ))
        return clean_plain_summary(_extract_output_text(interaction).strip()).strip()

    def render_detail(
        self,
        doc: Document,
        format: str = "adoc",
        focus: str | None = None,
        *,
        template: str,
        effort: str | None = None,
    ) -> str:
        """원문을 가독 렌더(MD 또는 ADOC)로 '편하게 읽을 수 있는 글'로 재구성(요약 아님).

        짧은 summary 와 별개 — 원문을 직접 안 읽어도 핵심·맥락·세부를 파악할 수 있게 여러 단락(대략 A4 1~2장)으로 푼다. 구조화 추출과 독립된 별도 호출이라 그래프에 영향 없음.

        [동일 주제 출처 병합 전용, docs/implementation/EXPANSION.md §3.3b] doc.meta.extra_sources 가 있으면 (여러 출처가 합쳐진 문서) 목표 분량을 "A4 2~4장"으로 올리고 각 출처를 빠짐없이 통합 서술하라고 지시한다. 결과가 너무 짧으면(두 출처를 담기엔 부족) 목표를 2배씩 최대 2회 재시도(1x→2x→4x) — 정합성 문제가 아니라 품질 보정이라 fail-open(마지막 결과를 그대로 채택)."""
        body = _doc_to_prompt(doc)
        images = (doc.meta or {}).get("images") or []
        merged = bool((doc.meta or {}).get("extra_sources"))
        focus_val = focus
        text = self._render_detail_call(
            body, images, merged=merged, scale=1, template=template, focus=focus_val, effort=effort
        )
        if merged:
            for scale in (2, 4):
                if len(text) >= _MERGED_DETAIL_MIN_CHARS:
                    break
                text = self._render_detail_call(
                    body, images, merged=merged, scale=scale, template=template, focus=focus_val, effort=effort
                )
        return text

    def _render_detail_call(
        self,
        body: str,
        images: list,
        *,
        merged: bool,
        scale: int,
        template: str,
        focus: str | None = None,
        effort: str | None = None,
    ) -> str:
        prompt = render_detail_prompt(
            body, images, merged=merged, scale=scale, template=template, focus=focus
        )
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            generation_config=self._build_generation_config(effort=effort),
            store=False,
        ))
        return _extract_output_text(interaction).strip()

    def compose_presentation(
        self,
        doc: Document,
        *,
        summary: str | None = None,
        focus: str | None = None,
        slide_budget: int = 10,
        theme: str = "night",
        transition: str = "slide",
        effort: str | None = None,
    ) -> str:
        """원문을 기반으로 reveal.js 전용 AsciiDoc 슬라이드 덱과 발표자 노트를 집필."""
        from .prompts import clean_code_fence, compose_presentation_prompt_adoc

        body = _doc_to_prompt(doc)
        title = (doc.title or doc.url or "Claire Bible Presentation").strip()
        author = doc.author
        published_at = doc.published_at
        focus_val = focus
        images_val = (doc.meta or {}).get("images")

        prompt = compose_presentation_prompt_adoc(
            title=title,
            detail=body,
            summary=summary,
            author=author,
            published_at=published_at,
            focus=focus_val,
            slide_budget=slide_budget,
            theme=theme,
            transition=transition,
            images=images_val,
        )

        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            generation_config=self._build_generation_config(effort=effort),
            store=False,
        ))
        raw_text = _extract_output_text(interaction).strip()
        return clean_code_fence(raw_text)

    def classify_paper(
        self, doc: Document, *, effort: str | None = None
    ):
        """학술 논문(Research/Working Paper 등) 여부 판정 (경량 호출)."""
        from .classifier import PaperClassificationResult
        from .prompts import classify_paper_prompt

        author_hint = doc.author if doc.author else None
        prompt = classify_paper_prompt(doc.title or "", doc.raw_text or "", author_hint=author_hint)
        eff = effort or getattr(self.settings, "pdf_classifier_effort", "low")
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
            },
            generation_config=self._build_generation_config(effort=eff),
            store=False,
        ))
        raw_text = _extract_output_text(interaction)
        parsed = json.loads(raw_text)
        return PaperClassificationResult(
            bool(parsed.get("is_paper", False)),
            str(parsed.get("reason", "")),
            author=parsed.get("author"),
            title=parsed.get("title"),
        )

    def classify_watch(self, doc: Document) -> dict:
        """[주기 재확인] 문서가 '주기적으로 내용이 바뀌는 콘텐츠'인지 판단(별도 경량 호출).

        리더보드/벤치마크 순위표/실시간 통계/가격/랭킹 = watch(주기 재크롤 가치). 뉴스/블로그/논문/일회성 설명 = 1회성. rate limit 등 실패는 위로 raise(호출측이 비필수로 조용히 무시 — watch 미판단으로 남고 적재는 정상)."""
        prompt = classify_watch_prompt(watch_prompt_body(doc))
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": WatchClassification.model_json_schema(),
        }
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            response_format=response_format,
            generation_config=self._task_generation_config({"temperature": 0.0}),
            store=False,
        ))
        raw_text = _extract_output_text(interaction)
        try:
            return WatchClassification.model_validate_json(raw_text).model_dump()
        except Exception:
            try:
                return WatchClassification(**json.loads(raw_text)).model_dump()
            except Exception:  # noqa: BLE001
                return {"watch": False, "interval_days": None, "reason": "판정 파싱 실패"}

    def research(self, query: str, context: str, *, worldview: Worldview | None) -> dict:
        """맥락 고정 웹 조사(google_search grounding) → 한국어 보고서 + 출처.

        다의어 위험(사용자 요구): 키워드를 일반 의미가 아니라 **주어진 맥락 안에서의 의미로만** 해석하도록 강제하고, 맥락과 맞는 자료를 못 찾으면 지어내는 대신 INSUFFICIENT 를 선언하게 한다. 판정(judge_gate)은 별도 호출로 이중 방어."""
        prompt = research_prompt(query, context, worldview=worldview)
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            tools=[{"type": "google_search"}],
            generation_config=self._task_generation_config({"temperature": 0.3}),
            store=False,
        ))
        report = _extract_output_text(interaction).strip()
        sources: list[dict] = _extract_sources(interaction)
        return {"report": report, "sources": sources}

    @staticmethod
    def _coerce_judge_gate_result(raw_text: str, *, worldview: Worldview) -> dict:
        try:
            parsed_obj: Any = json.loads(raw_text)
        except Exception:
            parsed_obj = None
        try:
            judged = ResearchJudgement.model_validate_json(raw_text).model_dump()
        except Exception:
            if not isinstance(parsed_obj, dict):
                raise
            judged = ResearchJudgement(**parsed_obj).model_dump()
        if worldview == "fictional":
            has_explicit_bool = isinstance(parsed_obj, dict) and isinstance(parsed_obj.get("worldview_aligned"), bool)
            if not has_explicit_bool:
                judged["worldview_aligned"] = False
        return judged

    def judge_gate(self, query: str, context: str, report: str, *, worldview: Worldview = "real") -> dict:
        """조사 보고서가 '맥락 내 의미'와 일치하고 품질이 충분한지 별도 판정.

        research 호출과 분리된 fresh 호출(자기 채점 편향 완화). 판정 실패 시 0점 (fail-closed) — 불확실하면 그래프에 추가하지 않는다."""
        prompt = judge_gate_prompt(query, context, report, worldview=worldview)
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": ResearchJudgement.model_json_schema(),
        }
        interaction = None
        try:
            interaction = self._call(lambda: self.client.interactions.create(
                model=self._api_model(),
                input=prompt,
                response_format=response_format,
                generation_config=self._task_generation_config({"temperature": 0.0}),
                store=False,
            ))
            raw_text = _extract_output_text(interaction)
            return self._coerce_judge_gate_result(raw_text, worldview=worldview)
        except Exception as e:
            if _is_retryable(e) or _is_policy_error(e):
                raise  # rate limit 은 위로 — 호출측이 오류로 안내(자동복구 루프와 정합)
            try:
                if interaction is not None:
                    raw_text = _extract_output_text(interaction)
                    return self._coerce_judge_gate_result(raw_text, worldview=worldview)
            except Exception:  # noqa: BLE001
                pass
            return {"relevance": 0.0, "quality": 0.0, "same_subject": False, "worldview_aligned": False, "interpretation": "", "reason": f"판정 실패: {e}"}

    def select_followups(self, context: str, candidates: list[dict]) -> list[int]:
        """자동 확장 — 부모 문서 맥락에서 따라갈(파고들) 가치가 있는 링크를 선별."""
        if not candidates:
            return []
        prompt = select_followups_prompt(context, candidates)
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": FollowSelection.model_json_schema(),
        }
        interaction = None
        try:
            interaction = self._call(lambda: self.client.interactions.create(
                model=self._api_model(),
                input=prompt,
                response_format=response_format,
                generation_config=self._task_generation_config({"temperature": 0.0}),
                store=False,
            ))
            raw_text = _extract_output_text(interaction)
            sel = FollowSelection.model_validate_json(raw_text)
        except Exception as e:
            if _is_retryable(e) or _is_policy_error(e):
                raise  # rate limit 은 위로 — 호출측(expand-loop)이 재시도
            try:
                import json

                if interaction is not None:
                    raw_text = _extract_output_text(interaction)
                    sel = FollowSelection(**json.loads(raw_text))
                else:
                    return []
            except Exception:  # noqa: BLE001
                return []
        n = len(candidates)
        return [i for i in sel.follow if isinstance(i, int) and 0 <= i < n]

    def judge_same_entity(self, mc: MergeCandidate, *, worldview: Worldview = "real") -> bool:
        """두 엔티티가 동일한 대상인지 LLM 으로 판정(borderline 후보에만)."""
        prompt = judge_same_entity_prompt(mc, worldview=worldview)
        try:
            kwargs: dict[str, Any] = {"model": self._api_model(), "input": prompt, "store": False}
            gen_cfg = self._task_generation_config()
            if gen_cfg is not None:
                kwargs["generation_config"] = gen_cfg
            interaction = self._call(lambda: self.client.interactions.create(**kwargs))
            text = _extract_output_text(interaction)
            return text.strip().upper().startswith("SAME")
        except Exception as e:  # noqa: BLE001
            if _is_policy_error(e):
                raise
            return False  # 판정 실패 시 보수적으로 분리(거짓 병합 방지)

    def judge_relationship(self, rc: RelationCandidate, *, worldview: Worldview = "real") -> RelationJudgement:
        """두 엔티티 간의 유의미한 온톨로지 관계 성립 여부 및 방향/타입을 LLM으로 판정 (Phase 2)."""
        prompt = judge_relationship_prompt(rc, worldview=worldview)
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": RelationJudgement.model_json_schema(),
        }
        interaction = None
        try:
            interaction = self._call(lambda: self.client.interactions.create(
                model=self._api_model(),
                input=prompt,
                response_format=response_format,
                generation_config=self._task_generation_config({"temperature": 0.0}),
                store=False,
            ))
            raw_text = _extract_output_text(interaction)
            return RelationJudgement.model_validate_json(raw_text)
        except Exception as e:
            if _is_retryable(e) or _is_policy_error(e):
                raise
            try:
                import json

                if interaction is not None:
                    raw_text = _extract_output_text(interaction)
                    return RelationJudgement(**json.loads(raw_text))
            except Exception:  # noqa: BLE001
                pass
            return RelationJudgement(has_relation=False, reason="Evaluation failed or unavailable")

    def judge_worldview(self, request: WorldviewJudgementRequest, *, document_id: str | None = None) -> WorldviewJudgement:
        """Judge the worldview of the not-judged units of a stored extraction (`worldview-judge-v1`). The answer comes in the strict JSON mode of the answer schema. An answer that is not a JSON object raises ``WorldviewJudgementError``; the caller does not store a judgement then."""
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": worldview_judgement_json_schema(),
        }
        prompt = judge_worldview_prompt(request)
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=prompt,
            response_format=response_format,
            generation_config=self._task_generation_config({"temperature": 0.0}),
            store=False,
        ))
        raw_text = _extract_output_text(interaction)
        result = parse_worldview_judgement(raw_text)
        result.model = self.model
        result.prompt_version = WORLDVIEW_JUDGE_PROMPT_VERSION
        return result

    def judge_document_merge(
        self,
        candidates: Sequence[Any],
        *,
        candidate_kind: str = "unknown",
        signals: dict[str, Any] | list[str] | None = None,
        rejected_member_ids: Sequence[str] | None = None,
        rejected_note: str | None = None,
        effort: str | None = None,
        nonce: str | None = None,
    ) -> DocumentMergeJudgement:
        """Classify candidate documents for merge or split using sealed JSON schema output without fallback."""
        prompt = build_document_merge_prompt(
            candidates,
            candidate_kind=candidate_kind,
            signals=signals,
            rejected_member_ids=rejected_member_ids,
            rejected_note=rejected_note,
            nonce=nonce,
        )
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": DocumentMergeJudgement.model_json_schema(),
        }
        gen_cfg = self._build_generation_config(extra={"temperature": 0.0}, effort=effort) if effort is not None else self._task_generation_config({"temperature": 0.0})
        kwargs: dict[str, Any] = {
            "model": self._api_model(),
            "input": prompt.user_prompt,
            "system_instruction": prompt.system_instruction,
            "response_format": response_format,
            "store": False,
        }
        if gen_cfg is not None:
            kwargs["generation_config"] = gen_cfg
        interaction = self._call(lambda: self.client.interactions.create(**kwargs))
        raw_text = _extract_output_text(interaction).strip()
        tin, tout = _usage_tokens(interaction)
        record_last_judge_usage(model=self.model, input_tokens=tin, output_tokens=tout, raw_output=raw_text)
        payload_text = raw_text
        if payload_text.startswith("```"):
            payload_text = re.sub(r"^```(?:json)?", "", payload_text).strip().rstrip("`").strip()
        return DocumentMergeJudgement.model_validate_json(payload_text)

    def review_plugin_submission(
        self,
        *,
        plugin_id: str,
        failed_url: str,
        manifest_toml: str,
        files: dict[str, str],
    ) -> PluginSecurityReview:
        """Audit an untrusted submitted ingest adapter plugin using strict JSON schema output."""
        system_prompt, user_prompt = build_plugin_review_prompt(
            plugin_id=plugin_id,
            failed_url=failed_url,
            manifest_toml=manifest_toml,
            files=files,
        )
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": plugin_security_review_json_schema(),
        }
        interaction = self._call(lambda: self.client.interactions.create(
            model=self._api_model(),
            input=user_prompt,
            system_instruction=system_prompt,
            response_format=response_format,
            generation_config=self._task_generation_config({"temperature": 0.0}),
            store=False,
        ))
        raw_text = _extract_output_text(interaction).strip()
        if raw_text.startswith("```"):
            raw_text = re.sub(r"^```(?:json)?", "", raw_text).strip().rstrip("`").strip()
        return PluginSecurityReview.model_validate_json(raw_text)


def _images_block(images: list[dict]) -> str:
    """render_detail 프롬프트에 끼울 '후보 이미지' 블록 — LLM 큐레이션 지시.

    fetcher 가 휴리스틱으로 1차 거른 본문 이미지 후보를 번호·alt·캡션과 함께 제시하고, 이해에 실제로 도움 되는 것만(다이어그램·차트·스크린샷·도식) 적절한 위치에 마크다운 이미지로 넣게 한다. 장식/로고/아이콘/중복은 빼라고 명시(최종 선별=LLM)."""
    if not images:
        return ""
    listing = "\n".join(
        f"[{i}] url: {('/image?p=' + im['local']) if im.get('local') else im.get('url', '')}\n"
        f"    alt: {im.get('alt', '') or '(없음)'}"
        + (f"\n    caption: {im['caption']}" if im.get("caption") else "")
        for i, im in enumerate(images)
    )
    return (
        "\n[원문에서 수집한 이미지 후보]\n"
        "원칙: **내용 이해에 꼭 필요한 그림만** 넣는다. 글로 설명하기 어려운 정보를 그림이 "
        "직접 전달하고, 그 그림이 없으면 이해가 떨어지는 경우에만 삽입하라 — 즉 구조도·"
        "아키텍처 다이어그램, 데이터 차트/그래프, 알고리즘·플로우 도식, 핵심을 보여주는 "
        "스크린샷 같은 **설명적 그림**. 관련 내용 바로 옆에 마크다운 `![설명](url)` 으로 넣되 "
        "url 은 목록 값을 한 글자도 바꾸지 말고 그대로, alt 설명은 한국어(문어체/명사구)로 달아라.\n"
        "**그리고 이미지 바로 다음 줄(빈 줄 없이)에 그 그림이 무엇을 보여주는지 본문 맥락에 "
        "근거한 한 줄 캡션을 이탤릭(`*...*`)으로 달아라(문어체 서술)** — alt 는 그림이 깨질 때만 보이므로 "
        "실제로 읽히는 설명은 이 캡션이다. 원문 캡션이 있으면 그것을 다듬어 쓰고, 없으면 본문 "
        "맥락으로 설명하되 원문에 없는 사실은 지어내지 마라.\n"
        "다음은 절대 넣지 마라: 대표/히어로/썸네일/소셜카드 이미지, 장식·분위기 사진, "
        "인물·프로필 사진, 로고·아이콘, 본문 이해와 무관하거나 그저 '예쁜' 이미지. **애매하면 "
        "넣지 마라.** 필요한 설명적 그림이 하나도 없으면 한 장도 넣지 않는다(그게 정상이다).\n"
        f"{listing}\n"
    )


def _coerce(text: str | None) -> ExtractionResult:
    import json

    if not text:
        return ExtractionResult()
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(json)?", "", s).strip().rstrip("`").strip()
    result = None
    try:
        result = ExtractionResult.model_validate(json.loads(s))
    except Exception:  # noqa: BLE001
        m = re.search(r"\{.*\}", s, re.DOTALL)
        if m:
            try:
                result = ExtractionResult.model_validate(json.loads(m.group(0)))
            except Exception:  # noqa: BLE001
                pass
    if result is None:
        result = ExtractionResult(summary="")

    if result.summary:
        result.summary = clean_plain_summary(result.summary)

    if not result.summary or not result.summary.strip():
        result.summary = ""
    return result
