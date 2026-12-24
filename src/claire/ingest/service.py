"""IngestService — 적재의 단일 진입점(모듈화).

텔레그램 DM · 로컬 inject API · CLI 가 모두 이 클래스를 통해 적재한다 = 사용자가 말한 "내가 DM 던지는 것과 동일한 통로". provider 는 1회 생성해 보유하고, DB 커넥션은 호출마다 짧게 연다(WAL + busy_timeout 로 다중 프로세스 안전).
"""

from __future__ import annotations

import functools
import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from ..accounts import server_tier
from ..accounts.provider_policy import (
    ProviderContext,
    ProviderPolicyError,
    admin_context,
    clamp_effort,
    require_feature,
    resolve_provider_context,
    settings_for_context,
    validate_ingest_effort,
)
from ..collaboration import worldview as worldview_mod
from ..core.config import Settings
from ..ontology.base import Document
from ..extract.provider import ServerEmbedOnlyProvider, UnavailableProvider, _accepts_kwarg, get_embed_provider, get_provider
from ..core.secret_scrub import scrub_exception, scrub_text
from ..store import auth_db as _auth_db
from ..retrieval.query import SearchMode
from ..store import db as dbm
from ..store import layer_bridges
from ..store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager, personal_kb_label
from ..store.vectors import make_vector_store
from .extraction_mode import available_extraction_modes, parse_extraction_mode
from .fetchers.base import bound_fetch_settings
from .pipeline import (
    IngestReport,
    _condense_overlong_summary,
    _effective_provider_effort,
    _fetch_settings_for_staging,
    _guess_kind,
    error_text,
    extract_resolve_store,
    ingest,
    provider_effort,
    STAGED_INGEST_MESSAGE,
)
from .queue_manager import _safe_raw_file_path
from .router import fetch as default_fetch
from .router import kept_file_fetcher, require_http_source


def _refuse_file_without_kept_copy(payload: str, *, full_content: bool = False) -> Document:
    """The fetch function of a ``file`` inbox row with no kept file: the server does not read a local path again (only the operator CLI reads a local file)."""
    del payload, full_content
    from .fetchers.base import FetchError

    raise FetchError("the server keeps no copy of this file; ingest the file again (./cb-manuscript app ingest <path> on the host, or a new upload)")


# 이 스레드(컨텍스트)가 이미 잡은 BYOK 작업 자리의 계정. 중첩 호출(확장 → 자식 적재, 복구 → 재적재)이 자리를 두 번 잡지 않게 한다.
_JOB_SLOT_HELD: ContextVar[int | None] = ContextVar("claire_job_slot_account", default=None)
# 이미 일 적재 1건을 예약한 적재(복합 적재 → 내부 ingest)가 다시 예약하지 않게 한다.
_INGEST_RESERVED: ContextVar[bool] = ContextVar("claire_ingest_reserved", default=False)
# 자동 복구 재적재는 이미 예약된 건의 재시도다. 일 적재 건수를 다시 세지 않는다.
_UNRESERVED_SOURCES: tuple[str, ...] = ("recover",)
# Default threshold (seconds) after which a non-active raw_inbox row still in status='received' is requeued as interrupted_by_restart.
DEFAULT_STALE_RECEIVED_SEC: float = 1800.0


def _blocked_context(account_id: int | None) -> ProviderContext:
    """컨텍스트를 정할 수 없는 멤버 테마(계정 없음·정지·키 거부 등)의 fail-closed 컨텍스트. LLM·STT·VLM이 모두 꺼진다."""
    return ProviderContext(
        account_id=account_id,
        is_admin=False,
        source="none",
        provider="none",
        model="",
        embed_model="",
        effort="none",
        credential_key="blocked",
    )


def resolve_service_context(
    settings: Any, account_id: int | None
) -> tuple[ProviderContext, ProviderPolicyError | None]:
    """테마 소유 계정의 ``ProviderContext``. 정할 수 없으면 (fail-closed 컨텍스트, 정책 예외)."""
    if account_id is None:
        return admin_context(settings), None
    try:
        return resolve_provider_context(int(account_id), settings=settings), None
    except ProviderPolicyError as exc:
        return _blocked_context(int(account_id)), exc


def _provider_context_state(settings: Any, account_id: int | None) -> tuple | None:
    """A value that stays the same while ``resolve_service_context`` gives the same result for the account, read without a decryption of the personal key. None: the function cannot tell, and the caller resolves the context.

    The provider context comes from ``claire.db`` (the account, the server tier, the languages, the knowledge base row behind ``settings``), from the provider fields of ``settings``, and from the personal key rows of the account in ``auth.db``. The value is the change token of ``claire.db`` (``dbm.db_change_token``), those fields (a key only as its hash of this process), and the stored form of those key rows. A change token of ``auth.db`` is not usable here: each resolution records its decryption in ``auth.db``.

    Take the value before the resolution: a change between the two makes the next value different.
    """
    db_file = getattr(settings, "db_file", None)
    data_dir = getattr(settings, "data_dir", None)
    if db_file is None or data_dir is None:
        return None
    token = dbm.db_change_token(db_file)
    if token is None:
        return None
    fields = (
        getattr(settings, "provider", None),
        getattr(settings, "gemini_model", None),
        getattr(settings, "gemini_effort", None),
        getattr(settings, "gemini_embed_model", None),
        hash(getattr(settings, "gemini_api_key", None)),
        hash(getattr(settings, "server_gemini_api_key", None)),
        repr(getattr(settings, "feature_routing", None)),
    )
    if account_id is None:
        return (token, fields, None)
    auth_file = _auth_db.auth_db_path(data_dir)
    if not auth_file.is_file():
        return (token, fields, ())
    from ..store import provider_keys as _provider_keys

    try:
        # ``mode=rw`` opens only a file that exists. The connection only reads (``query_only``); as a read-write connection it removes the ``-wal`` and ``-shm`` files at its close when it is the last one, as ``connect_auth_db`` does, thus a read leaves no file in the data directory.
        conn = sqlite3.connect(auth_file.resolve().as_uri() + "?mode=rw", uri=True, timeout=5.0)
        try:
            conn.execute("PRAGMA query_only=ON;")
            key_rows = _provider_keys.key_rows_state(conn, account_id=int(account_id))
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return (token, fields, key_rows)


def _file_stat_sig(path: Path) -> tuple[int, int, int] | None:
    """Return a file stat signature ``(st_ino, st_mtime_ns, st_size)`` or ``None`` when absent."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _runtime_config_signature(data_dir: Any) -> tuple[tuple[int, int, int] | None, tuple[int, int, int] | None]:
    """Return stat signatures for ``providers.json`` and ``ingest_limits.json`` under ``data_dir``."""
    if not data_dir:
        return (None, None)
    base = Path(data_dir)
    return (_file_stat_sig(base / "providers.json"), _file_stat_sig(base / "ingest_limits.json"))


def _canonical_feature_models(feature_models: Any) -> tuple:
    """Return a hashable canonical tuple for ``ProviderContext.feature_models``."""
    if not isinstance(feature_models, dict) or not feature_models:
        return ()
    return tuple(
        (str(slot), tuple(sorted((str(k), str(v)) for k, v in spec.items())))
        for slot, spec in sorted(feature_models.items())
        if isinstance(spec, dict)
    )


def _update_standalone_stage_lineage(
    conn: sqlite3.Connection,
    doc: Document,
    provider: Any,
    *,
    stage: str,
    slot: str,
    effort: str | None,
    status: str,
    duration_ms: float,
    kb_id: int,
    detail: str = "",
) -> None:
    """Update one stage in ``doc.meta['model_lineage']`` after standalone regeneration and persist ``doc.meta``."""
    from ..extract.provider import LineageCollector

    slot_spec_fn = getattr(provider, "slot_spec", None)
    spec = slot_spec_fn(slot) if callable(slot_spec_fn) else None
    if isinstance(spec, (tuple, list)) and len(spec) >= 3:
        prov_name = str(spec[0] or "?")
        model_name = str(spec[1] or prov_name)
        req_eff = effort if effort is not None else (str(spec[2] or "") or None)
    else:
        prov_name = str(getattr(provider, "name", "?") or "?")
        raw_model = getattr(provider, "model", "")
        model_name = str(raw_model if isinstance(raw_model, str) and raw_model else prov_name)
        req_eff = effort
    eff_label = _effective_provider_effort(provider, req_eff, slot=slot)
    if doc.meta is None:
        doc.meta = {}
    existing = doc.meta.get("model_lineage") if isinstance(doc.meta, dict) else None
    collector = LineageCollector()
    if isinstance(existing, dict):
        collector.events = [
            dict(ev)
            for ev in (existing.get("stages") or [])
            if isinstance(ev, dict) and ev.get("stage") != stage
        ]
        collector.jev = dict(existing.get("jev") or {})
        collector.decisions_shadow = dict(existing.get("decisions_shadow") or {})
    collector.record_stage(
        stage=stage,
        requested_provider=prov_name,
        requested_model=model_name,
        requested_effort=eff_label,
        final_provider=prov_name,
        final_model=model_name,
        status=status,
        duration_ms=duration_ms,
        detail=detail,
    )
    doc.meta["model_lineage"] = collector.summarize()
    dbm.update_document_meta(conn, doc.id, doc.meta, kb_id=kb_id)


def _extract_doc_lineage_models(meta: Any) -> list[str]:
    """Return unique non-embedding LLM models recorded in ``doc.meta['model_lineage']``."""
    if not isinstance(meta, dict):
        return []
    lineage = meta.get("model_lineage")
    if not isinstance(lineage, dict):
        return []
    seen: list[str] = []
    stages = lineage.get("stages")
    if isinstance(stages, list):
        for ev in stages:
            if not isinstance(ev, dict):
                continue
            if ev.get("stage") == "embed" or ev.get("status") == "error":
                continue
            m = str(ev.get("final_model") or ev.get("model") or "").strip()
            if m and m not in seen:
                seen.append(m)
    if not seen:
        final_models = lineage.get("final_output_models")
        if isinstance(final_models, dict):
            for stage_name, info in final_models.items():
                if stage_name == "embed" or not isinstance(info, dict) or info.get("status") == "error":
                    continue
                m = str(info.get("model") or "").strip()
                if m and m not in seen:
                    seen.append(m)
    return seen


def context_cache_key(ctx: ProviderContext | None, error: BaseException | None = None) -> tuple:
    """풀·루프 캐시 키. 자격(``credential_key``)·출처(``source``)·등급이 바뀌면 서비스를 새로 만든다. 키 원문은 넣지 않는다."""
    if ctx is None:
        return ("none",)
    return (
        ctx.account_id,
        ctx.is_admin,
        ctx.source,
        ctx.credential_key,
        ctx.provider,
        ctx.model,
        ctx.embed_model,
        ctx.effort,
        ctx.tier,
        _canonical_feature_models(getattr(ctx, "feature_models", None)),
        ctx.languages,
        getattr(error, "code", None),
    )


@contextmanager
def _reserved_ingest():
    token = _INGEST_RESERVED.set(True)
    try:
        yield True
    finally:
        _INGEST_RESERVED.reset(token)


def _scrub_optional(text: Any) -> Any:
    """``None``은 그대로, 나머지는 비밀을 지운 문자열(설계 §11.3)."""
    if text is None:
        return None
    from ..core.secret_scrub import scrub_text

    return scrub_text(text)


def attach_member_hooks(provider: Any, ctx: ProviderContext | None, auth_db_path: Path | str) -> Any:
    """멤버 컨텍스트면 API 프로바이더(``usage_hooks`` 속성이 있는 것)에 원장 훅을 붙인다. 관리자는 None 그대로."""
    if provider is None or ctx is None or ctx.is_admin or ctx.account_id is None:
        return provider
    if hasattr(provider, "usage_hooks") and not isinstance(provider, (UnavailableProvider, ServerEmbedOnlyProvider)):
        provider.usage_hooks = server_tier.usage_hooks_for(ctx, auth_db_path=auth_db_path)
    return provider


def _service_job(*, slot: bool = True):
    """서비스 메서드를 계정 컨텍스트 안에서 돌린다: fetcher·파이프라인 설정을 묶고, BYOK 동시 작업 자리를 잡는다."""

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            with self.job_scope(slot=slot):
                result = fn(self, *args, **kwargs)
            run_waiting_merge_jobs(getattr(self, "base_settings", None))
            run_theme_judgement_if_due(getattr(self, "base_settings", None))
            return result

        return wrapper

    return deco


log = logging.getLogger("claire.ingest.service")


def run_theme_judgement_if_due(settings: Any) -> bool:
    """Run the subject judgement when it is due (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 8.2 rule 10: once a day, or when a knowledge base has 20 new visible documents). Each service job calls this when it ends, so the API and the worker loops run it. A server without a shared knowledge base has no themes: nothing runs. A failure is in the log and never fails the caller."""
    if settings is None:
        return False
    try:
        from ..collaboration import theme_judgement

        conn = dbm.connect_existing(settings.db_file)
        try:
            if conn.execute("SELECT 1 FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL LIMIT 1").fetchone() is None:
                return False
            if not theme_judgement.run_is_due(conn):
                return False
            theme_judgement.run_judgement(conn)
            conn.commit()
            # Design Section 9.9 rule 4: after each judgement run the automatic rules run; then the merge jobs of the new contributions.
            from ..collaboration import auto_contribution

            from ..collaboration.contributions import canonical_origin

            made = auto_contribution.run_all(conn, origin=canonical_origin(settings))
        finally:
            conn.close()
        if made:
            run_waiting_merge_jobs(settings)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("subject judgement did not run: %s", type(exc).__name__)
        return False


# One runner of merge jobs at a time in a process. A merge job finds the entities of the knowledge base that agree with its copy and then writes: two jobs of one knowledge base that run at the same time do not see the entities of each other, and the result has an entity two times or loses an authority identifier. Each answer to a federation request starts a runner (``knowledge_federation_internal._after_answer``), thus two requests that follow each other closely gave two runners at the same time.
_MERGE_JOB_RUN_LOCK = threading.RLock()


def run_waiting_merge_jobs(settings: Any) -> int:
    """Run the contribution merge jobs that wait (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.1 and 9.5), with the provider of the server and the settings of each knowledge base. Return the count of jobs that ran.

    ``settings`` are the settings of the server, not the copy for the provider context of an account: the server pays the embeddings of a merge job (CT24). A failure is in the log and never fails the caller. A caller waits while another caller of this process runs jobs (``_MERGE_JOB_RUN_LOCK``), and then runs the jobs that still wait.
    """
    if settings is None:
        return 0
    try:
        from ..collaboration import contributions

        with _MERGE_JOB_RUN_LOCK:
            conn = dbm.connect_existing(settings.db_file)
            try:
                if not contributions.has_pending_merge_jobs(conn):
                    return 0
                manager = get_kb_manager(settings)
                providers: dict[int, Any] = {}

                def _settings(kb_id: int) -> Any:
                    return manager.get_settings_for_kb(kb_id, settings)

                def _provider(kb_id: int) -> Any:
                    if kb_id not in providers:
                        providers[kb_id] = get_provider(_settings(kb_id))
                    return providers[kb_id]

                return len(contributions.run_pending_merge_jobs(conn, _provider, _settings))
            finally:
                conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("contribution merge jobs did not run: %s", type(exc).__name__)
        return 0


@contextmanager
def _item_context(
    reporter: Any | None,
    on_progress: Callable[[str, str], None] | None,
    index: int,
    item_id: str,
    title: str = "",
    url: str = "",
):
    """ProgressReporter 또는 on_progress 콜백을 공통 인터페이스로 래핑."""
    if reporter is not None and hasattr(reporter, "item"):
        with reporter.item(index, item_id, title=title, url=url) as step_cb:
            yield step_cb
    else:
        def step_cb(stage: str, detail: str = "") -> None:
            if on_progress is not None:
                try:
                    on_progress(stage, detail)
                except Exception:
                    pass

        yield step_cb


def _inbox_extraction_mode(row: Any) -> str | None:
    """The extraction mode that the request of an inbox row selected (v45 ``raw_inbox.extraction_mode``): a retry takes the same mode. A row from before v45 has none, and the retry takes the default mode of the account."""
    try:
        value = row["extraction_mode"]
    except (IndexError, KeyError):
        return None
    return value if value in ("provider", "client") else None


def _active_ingest_payloads(data_dir: Path | str | None, *, kb_id: int | None = None) -> list[str]:
    """Return payload strings for active jobs under data_dir so stale-received recovery does not requeue running ingests."""
    if not data_dir:
        return []
    base = Path(data_dir)
    if not base.exists():
        return []
    from .active import get_active_jobs

    payloads: list[str] = []
    for job in get_active_jobs(base):
        if not isinstance(job, dict) or not job.get("active"):
            continue
        if kb_id is not None:
            job_kb = job.get("kb_id")
            if job_kb is not None:
                try:
                    if int(job_kb) != int(kb_id):
                        continue
                except (TypeError, ValueError):
                    continue
        payload = job.get("payload")
        if isinstance(payload, str) and payload.strip():
            payloads.append(payload)
    return payloads


class IngestService:
    _kb_id: int = 0

    @property
    def kb_id(self) -> int:
        return getattr(self, "_kb_id", 0)

    @kb_id.setter
    def kb_id(self, value: int) -> None:
        self._kb_id = value

    def __init__(
        self,
        settings: Settings,
        provider: Any | None = None,
        kb_id: int | None = None,
        account_id: int | None = None,
        provider_context: ProviderContext | None = None,
        provider_error: ProviderPolicyError | None = None,
        embed_provider: Any | None = None,
    ):
        """테마 하나의 적재 서비스.

        테마 소유 계정의 ``ProviderContext``(설계 §10.2)를 정해 ``self.s``(컨텍스트를 입힌 설정 사본)와 ``self.provider``를 만든다.
        관리자(소유 계정 없음 포함)는 지금과 같다: ``self.s``는 넘겨받은 설정 그대로다. ``provider``를 넘기면 그대로 쓴다(호출자 책임).
        """
        self.base_settings = settings
        self.kb_id = kb_id if kb_id is not None else getattr(settings, "kb_id", 0)
        self.account_id = account_id if account_id is not None else getattr(settings, "account_id", None)
        if self.account_id is None:
            try:
                tm = get_kb_manager(settings)
                theme = tm.get_kb(self.kb_id)
                self.account_id = getattr(theme, "account_id", None)
            except Exception:
                pass
        self.provider_error: ProviderPolicyError | None = provider_error
        if provider_context is None:
            provider_context, self.provider_error = resolve_service_context(settings, self.account_id)
        self.provider_context: ProviderContext = provider_context
        if provider_context.is_admin:
            self.s = settings
        else:
            self.s = settings_for_context(settings, provider_context)
        self.provider = provider if provider is not None else self._build_provider()
        if embed_provider is not None:
            self.embed_provider = embed_provider
        elif self.provider_context.is_admin:
            self.embed_provider = self.provider
        else:
            self.embed_provider = self._build_embed_provider()

    # --- 계정 컨텍스트 (P4, 설계 §10.2–§10.3) ---------------------------------------------

    @property
    def is_member_context(self) -> bool:
        ctx = getattr(self, "provider_context", None)  # __init__을 거치지 않은 대역은 관리자 경로
        return ctx is not None and not (ctx.is_admin or ctx.account_id is None)

    @property
    def auth_db_path(self) -> Path:
        return _auth_db.auth_db_path(self.s.data_dir)

    def _build_provider(self) -> Any:
        """컨텍스트 사본으로 프로바이더를 만들고 멤버면 예산 훅을 붙인다. 컨텍스트를 못 정했으면 그 오류를 내는 자리표시자."""
        if self.provider_error is not None:
            return UnavailableProvider(scrub_exception(self.provider_error), error=self.provider_error)
        prov = get_provider(self.s)
        attach_member_hooks(prov, self.provider_context, self.auth_db_path)
        return prov

    def _build_embed_provider(self) -> Any:
        """Build embedding provider via get_embed_provider and attach member usage hooks only for BYOK accounts."""
        prov = get_embed_provider(self.s, provider_error=self.provider_error)
        ctx = getattr(self, "provider_context", None)
        if self.provider_error is None and ctx is not None and not ctx.is_admin and ctx.source == "byok":
            attach_member_hooks(prov, ctx, self.auth_db_path)
        return prov

    @contextmanager
    def job_scope(self, *, slot: bool = True):
        """fetcher·파이프라인이 ``self.s``를 쓰게 묶고, 멤버 BYOK면 동시 작업 자리를 잡는다(중첩 호출은 한 자리)."""
        with bound_fetch_settings(getattr(self, "s", None)):
            ctx = getattr(self, "provider_context", None)
            if not slot or not self.is_member_context or _JOB_SLOT_HELD.get() == ctx.account_id:
                yield
                return
            with server_tier.job_slot(ctx):
                token = _JOB_SLOT_HELD.set(ctx.account_id)
                try:
                    yield
                finally:
                    _JOB_SLOT_HELD.reset(token)

    def require_feature(self, feature: str) -> None:
        """멤버 컨텍스트에서 기능이 꺼져 있으면 ``ProviderNotAllowed``(관리자는 통과)."""
        require_feature(getattr(self, "provider_context", None), feature)

    def _reserve_ingest(self, source: str) -> None:
        """멤버 적재 1건을 예약한다(일 적재 상한, BYOK 포함). 관리자는 통과."""
        if not self.is_member_context or _INGEST_RESERVED.get():
            return
        if source.startswith(_UNRESERVED_SOURCES):
            return
        server_tier.check_ingest_allowed(self.provider_context, auth_db_path=self.auth_db_path)

    def _require_usable_provider(self) -> None:
        """An ingest in the API mode stops before the fetch when the job cannot use the API of the account (``provider_error``: a rejected key, a key refused in a worker loop process, an account that is not active). The context of such a job has no STT and no VLM: a fetch would store a document without its transcript or its image descriptions, and the extraction would fail after it (C2)."""
        if self.provider_error is not None:
            raise self.provider_error

    def _reject_ingest(
        self,
        exc: BaseException,
        payload: str,
        *,
        source: str,
        inbox_id: int | None,
        inbox_kind: str | None,
        user_id: int | None,
        chat_id: int | None,
        file_ref: str | None,
        file_name: str | None,
        extraction_mode: str | None = None,
    ) -> IngestReport:
        """적재가 정책으로 막혔다. 원문은 ``raw_inbox``에 남기고(A1) 오류(``code: …``)를 기록한다."""
        report = IngestReport()
        report.error = error_text(exc, prefix="ingest_rejected: ")
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            if inbox_id is None:
                inbox_id = dbm.log_inbox(
                    conn, source=source, payload=payload, kind=inbox_kind or _guess_kind(payload),
                    user_id=user_id, chat_id=chat_id, file_name=file_name, file_ref=file_ref,
                    kb_id=self.kb_id, extraction_mode=extraction_mode,
                )
            dbm.update_inbox(conn, inbox_id, status="error", error=report.error, kb_id=self.kb_id)
        finally:
            conn.close()
        report.inbox_id = inbox_id
        return report

    def get_theme_label(self) -> str:
        try:
            tm = get_kb_manager(self.s)
            theme = tm.get_kb(self.kb_id)
            if theme and theme.label:
                return theme.label
            if getattr(theme, "is_personal", False) or self.kb_id <= 0:
                return personal_kb_label()
        except KnowledgeBaseNotFound:
            # 삭제된 테마를 테마 0의 레이블로 표시하거나 그대로 적재하지 않는다
            raise
        except Exception:
            pass
        if self.kb_id <= 0:
            return personal_kb_label()
        return f"테마 #{self.kb_id}"

    def available_extraction_modes(self) -> list[str]:
        """The extraction modes of the account of this service, in the display order: the API first when the account has one, then the agent client queue (``extraction_mode.py``)."""
        return available_extraction_modes(self.s, ctx=getattr(self, "provider_context", None), provider_error=getattr(self, "provider_error", None))

    def resolve_extraction_mode(self, extraction_mode: str | None) -> str:
        """The extraction mode of one ingest: the given mode, or the default mode of the account (the first available mode) when the caller gives none. An unknown mode raises ``ValueError('invalid_extraction_mode')``."""
        if extraction_mode is None:
            return self.available_extraction_modes()[0]
        return parse_extraction_mode(extraction_mode)

    def ingest(
        self,
        payload: str,
        *,
        source: str,
        expand_max: int | None = None,
        user_id: int | None = None,
        chat_id: int | None = None,
        inbox_kind: str | None = None,
        file_ref: str | None = None,
        file_name: str | None = None,
        inbox_id: int | None = None,
        prefetched: Document | None = None,
        format: str | None = None,
        effort: str | None = None,
        full_content: bool = True,
        extraction_mode: str | None = None,
        requested_renditions: list[str] | None = None,
    ) -> IngestReport:
        """Ingest one item. ``extraction_mode="client"`` stages the raw content for an agent client with zero server LLM calls; ``None`` takes the default mode of the account."""
        tlabel = self.get_theme_label()
        mode = self.resolve_extraction_mode(extraction_mode)
        client_staging = mode == "client"
        if effort and not client_staging:
            effort = validate_ingest_effort(self.s, effort, ctx=getattr(self, "provider_context", None), allow_mock_standard=True)
        with ExitStack() as stack:
            try:
                stack.enter_context(self.job_scope())
                if not client_staging:
                    self._require_usable_provider()
                    self._reserve_ingest(source)
            except Exception as exc:  # noqa: BLE001 — 예산·동시 작업 상한, 원장 장애 모두 원문 보존 후 실패
                return self._reject_ingest(
                    exc, payload, source=source, inbox_id=inbox_id, inbox_kind=inbox_kind,
                    user_id=user_id, chat_id=chat_id, file_ref=file_ref, file_name=file_name,
                    extraction_mode=mode,
                )
            reserved = stack.enter_context(_reserved_ingest())
            del reserved
            return self._ingest_now(
                payload, source=source, expand_max=expand_max, user_id=user_id, chat_id=chat_id,
                inbox_kind=inbox_kind, file_ref=file_ref, file_name=file_name, inbox_id=inbox_id,
                prefetched=prefetched, format=format, effort=effort,
                full_content=full_content, tlabel=tlabel, extraction_mode=mode,
                requested_renditions=requested_renditions,
            )

    def _ingest_now(
        self,
        payload: str,
        *,
        source: str,
        expand_max: int | None,
        user_id: int | None,
        chat_id: int | None,
        inbox_kind: str | None,
        file_ref: str | None,
        file_name: str | None,
        inbox_id: int | None,
        prefetched: Any,
        format: str | None,
        effort: str | None,
        full_content: bool,
        tlabel: str,
        extraction_mode: str = "provider",
        requested_renditions: list[str] | None = None,
    ) -> IngestReport:
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
        em = self.s.expand_max if expand_max is None else expand_max
        # 자동 확장 enqueue 게이트: 사용자 설정 ON + 1차 적재(자식/복구/갱신 재적재 제외).
        auto = (self.s.auto_expand and em > 0
                and not source.startswith(("expand:", "recover", "replay", "refresh")))
        fmt = format or "adoc"
        tid = self.kb_id
        # The server reads a local file only for the inbound file that it kept itself (``file_ref``, inside ``data_dir/raw``); any other payload goes through the network-safe router. A ``file`` row without a kept file (a local file of the operator CLI, or an agent client upload) has no source that the server can read again.
        kept_fetch = None
        if prefetched is None and file_ref and payload.strip() == str(file_ref).strip():
            kept_fetch = kept_file_fetcher(self.s.data_dir, file_ref)
        elif prefetched is None and inbox_kind == "file":
            kept_fetch = _refuse_file_without_kept_copy
        try:
            return ingest(
                payload, conn=conn, provider=self.provider, vstore=vstore,
                fetch_fn=kept_fetch,
                data_dir=self.s.data_dir,
                expand_max=em, source=source, user_id=user_id, chat_id=chat_id,
                inbox_kind=inbox_kind, file_ref=file_ref, file_name=file_name,
                inbox_id=inbox_id, prefetched=prefetched, auto_expand=auto,
                format=fmt, effort=effort, full_content=full_content,
                kb_id=tid, theme_label=tlabel,
                settings=self.s, provider_context=getattr(self, "provider_context", None),
                account_id=getattr(self, "account_id", None),
                extraction_mode=extraction_mode,
                requested_renditions=requested_renditions,
            )
        finally:
            conn.close()

    def ingest_composite(
        self,
        file_path: Path | str,
        file_name: str,
        url: str,
        *,
        source: str = "telegram",
        expand_max: int | None = None,
        user_id: int | None = None,
        chat_id: int | None = None,
        effort: str | None = None,
        full_content: bool = True,
        inbox_id: int | None = None,
        format: str | None = None,
        extraction_mode: str | None = None,
    ) -> IngestReport:
        """첨부 파일과 외부 하이퍼링크를 단일 지식 문서로 통합 복합 적재. ``extraction_mode`` is as in ``ingest``."""
        mode = self.resolve_extraction_mode(extraction_mode)
        client_staging = mode == "client"
        with ExitStack() as stack:
            try:
                stack.enter_context(self.job_scope())
                if not client_staging:
                    self._require_usable_provider()
                    self._reserve_ingest(source)
            except Exception as exc:  # noqa: BLE001
                return self._reject_ingest(
                    exc, url, source=source, inbox_id=inbox_id, inbox_kind="composite",
                    user_id=user_id, chat_id=chat_id, file_ref=str(file_path), file_name=file_name,
                    extraction_mode=mode,
                )
            stack.enter_context(_reserved_ingest())
            return self._ingest_composite_now(
                file_path, file_name, url, source=source, expand_max=expand_max, user_id=user_id,
                chat_id=chat_id, effort=effort, full_content=(True if client_staging else full_content),
                inbox_id=inbox_id, format=format, extraction_mode=mode,
            )

    def _ingest_composite_now(
        self,
        file_path: Path | str,
        file_name: str,
        url: str,
        *,
        source: str,
        expand_max: int | None,
        user_id: int | None,
        chat_id: int | None,
        effort: str | None,
        full_content: bool,
        inbox_id: int | None,
        format: str | None,
        extraction_mode: str = "provider",
    ) -> IngestReport:
        import json
        from .composite import compose_composite_document, fetch_composite_components
        from ..extract.provider import emit_progress

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            if inbox_id is None:
                payload_meta = {
                    "url": url,
                    "attachment_name": file_name,
                    "effort": effort,
                    "full_content": full_content,
                    "kb_id": self.kb_id,
                }
                inbox_id = dbm.log_inbox(
                    conn,
                    source=source,
                    payload=json.dumps(payload_meta, ensure_ascii=False),
                    kind="composite",
                    user_id=user_id,
                    chat_id=chat_id,
                    file_name=file_name,
                    file_ref=str(file_path),
                    kb_id=self.kb_id,
                    extraction_mode=extraction_mode,
                )
        finally:
            conn.close()

        fetch_cfg = _fetch_settings_for_staging(self.s) if extraction_mode == "client" else self.s
        try:
            emit_progress("원문 및 첨부 파일 수집 중…")
            file_doc, url_doc, file_bytes = fetch_composite_components(
                Path(file_path), file_name, url, fetch_cfg, full_content=full_content
            )
        except Exception as e:
            conn2 = dbm.connect(self.s.db_file)
            try:
                dbm.update_inbox(conn2, inbox_id, status="error", error=error_text(e), kb_id=self.kb_id)
            finally:
                conn2.close()
            rep = IngestReport()
            rep.error = f"복합 자료 수집 실패: {error_text(e)}"
            rep.inbox_id = inbox_id
            return rep

        composite_doc = compose_composite_document(
            file_doc, url_doc, file_name, settings=fetch_cfg, file_bytes=file_bytes
        )

        return self.ingest(
            url,
            source=source,
            expand_max=expand_max,
            user_id=user_id,
            chat_id=chat_id,
            inbox_kind="composite",
            file_ref=str(file_path),
            file_name=file_name,
            inbox_id=inbox_id,
            prefetched=composite_doc,
            format=format,
            effort=effort,
            full_content=full_content,
            extraction_mode=extraction_mode,
        )

    @_service_job()
    def expand_document(self, document_id: str, *, limit: int | None = None) -> dict:
        """[자동 확장] 부모 문서의 링크를 LLM 이 선별→fetch→확장 게이트→통과 시 독립 문서로 적재.

        파고들지(select_followups)·쌓을지(judge_gate, 확장 게이트) 모두 LLM 결정. 깊이는 1 고정: 자식은 source='expand:<부모>' + expand_max=0 → 재확장 안 됨. 동일 주제 출처 병합은 하지 않는다(docs/implementation/EXPANSION.md §3): 설정 same_subject_merge 가 "shadow"면 게이트의 same_subject 판정을 same_subject_shadow 에 기록만 한다. 반환: {document_id, candidates, selected, stored, shadowed, skipped, followed[...]}
        """
        from ..expand.automatic import build_candidates, build_parent_context
        from ..expand.gate import passes_gate

        # 링크 확장은 서버 등급 기능이다(멤버는 tier.features 또는 BYOK). 관리자는 통과.
        self.require_feature("expand")
        cap = self.s.expand_max if limit is None else limit
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            doc = dbm.get_document(conn, document_id, kb_id=self.kb_id)
            if doc is None:
                return {"document_id": document_id, "error": "document not found"}
            context = build_parent_context(conn, doc, kb_id=self.kb_id)
            candidates = build_candidates(conn, doc, kb_id=self.kb_id)
        finally:
            conn.close()

        result = {"document_id": document_id, "candidates": len(candidates),
                  "selected": 0, "stored": 0, "shadowed": 0, "skipped": 0, "followed": []}
        if not candidates:
            return result

        # 1) 파고들지 = LLM. select 없으면(구 provider) 확장 안 함(보수적).
        select = getattr(self.provider, "select_followups", None)
        idxs = select(context, candidates) if select else []
        chosen = [candidates[i] for i in idxs][:cap]
        result["selected"] = len(chosen)

        judge = getattr(self.provider, "judge_gate", None)
        for c in chosen:
            url = c["url"]
            try:
                child = default_fetch(url)  # 판정용 1회 fetch (적재 시 prefetched 재사용)
            except Exception as e:  # noqa: BLE001
                result["skipped"] += 1
                result["followed"].append({"url": url, "stored": False, "error": error_text(e)})
                continue
            # 2) 쌓을지 = LLM(확장 게이트). judge 없으면 통과로 간주.
            rel, qual, same_subject = 1.0, 1.0, False
            if judge:
                report = f"{child.title or ''}\n{(child.raw_text or '')[:4000]}"
                j = judge(doc.title or "", context, report)
                rel = float(j.get("relevance") or 0.0)
                qual = float(j.get("quality") or 0.0)
                same_subject = bool(j.get("same_subject", False))
            if not passes_gate(rel, qual):
                result["skipped"] += 1
                result["followed"].append({"url": url, "stored": False,
                                           "relevance": rel, "quality": qual})
                continue

            # 3) 게이트 통과 = 독립 문서로 적재. 동일 주제 출처 병합은 하지 않는다(소유자 결정, 2026-11-18): 모드 "shadow"면 병합 판정만 기록한다.
            rep = self.ingest(url, source=f"expand:{document_id}", expand_max=0,
                              prefetched=child)
            stored = rep.error is None and not rep.duplicate
            if stored:
                result["stored"] += 1
            item = {"url": url, "stored": stored,
                    "title": rep.title, "duplicate": rep.duplicate,
                    "relevance": rel, "quality": qual,
                    "error": rep.error}
            if judge and self.s.same_subject_merge == "shadow":
                conn3 = dbm.connect(self.s.db_file)
                try:
                    dbm.record_same_subject_shadow(
                        conn3, kb_id=self.kb_id, parent_document_id=document_id, child_url=url,
                        child_document_id=rep.document_id if stored else None,
                        same_subject=same_subject, relevance=rel, quality=qual,
                        interpretation=str(j.get("interpretation") or ""), reason=str(j.get("reason") or ""))
                finally:
                    conn3.close()
                item["same_subject"] = same_subject
                result["shadowed"] += 1
            result["followed"].append(item)
        return result

    @_service_job()
    def run_expand_queue(
        self,
        *,
        limit: int = 0,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> list[dict]:
        """[자동 확장] 대기열의 pending 문서를 처리(expand-loop 데몬이 호출).

        각 문서를 expand_document 로 확장하고 done/error 로 마킹. 반환: 처리 요약 목록.
        """
        import json as _json

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        rows = dbm.pending_expand(conn, limit=limit, kb_id=self.kb_id)
        conn.close()

        out: list[dict] = []
        for idx, row in enumerate(rows, 1):
            did = row["document_id"]
            with _item_context(reporter, on_progress, idx, f"expand#{row['id']}:{did}", title=f"링크 확장 ({did})") as step_cb:
                step_cb("자동 확장 링크 선별 및 판정 중...")
                try:
                    res = self.expand_document(did)
                except Exception as e:  # noqa: BLE001
                    conn2 = dbm.connect(self.s.db_file)
                    try:
                        dbm.update_expand(conn2, row["id"], status="error", error=error_text(e), kb_id=self.kb_id)
                    finally:
                        conn2.close()
                    out.append({"document_id": did, "error": error_text(e)})
                    continue
                status = "error" if res.get("error") else "done"
                conn2 = dbm.connect(self.s.db_file)
                try:
                    dbm.update_expand(conn2, row["id"], status=status,
                                      error=_scrub_optional(res.get("error")), result=_json.dumps(res)[:2000], kb_id=self.kb_id)
                finally:
                    conn2.close()
                out.append(res)
        return out

    @_service_job()
    def refresh_document(
        self,
        document_id: str,
        payload: str,
        *,
        format: str | None = None,
        on_progress: Callable[[str, str], None] | None = None,
        extraction_mode: str | None = None,
    ) -> dict:
        """[복원] 한 문서를 원본 payload 로 재fetch→재추출하여 in-place 갱신.

        - 새 content_hash 가 기존과 같으면 'nochange'(내용 동일 → 재추출 생략).
        - 다르면 documents 행을 같은 id 로 갱신(엔티티 sources 연결 보존) + 새 artifact
          보관 + 재추출/해소/관계. 새로 잡힌 엔티티는 기존 그래프에 누적된다. 반환: {status, document_id, old_len, new_len, ...}
        """
        if not document_id:
            return {"status": "error", "document_id": document_id,
                    "error": "document_id required"}
        client_staging = self.resolve_extraction_mode(extraction_mode) == "client"
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
        try:
            old = dbm.get_document_row(conn, document_id, kb_id=self.kb_id)
            if old is None:
                return {"status": "error", "document_id": document_id,
                        "error": "document not found"}
            old_len = len(old["raw_text"]) if old["raw_text"] else 0

            if on_progress:
                on_progress("원문 재수집 (Refetching from payload)...", payload[:40])

            try:
                require_http_source(payload)
                if client_staging:
                    with bound_fetch_settings(_fetch_settings_for_staging(self.s)):
                        try:
                            doc = default_fetch(payload, full_content=True)
                        except TypeError:
                            doc = default_fetch(payload)
                else:
                    try:
                        doc = default_fetch(payload, full_content=True)
                    except TypeError:
                        doc = default_fetch(payload)
            except Exception as e:  # noqa: BLE001
                return {"status": "error", "document_id": document_id, "error": error_text(e)}

            doc.id = document_id
            from .pipeline import (
                _store_required_doc_attachments,
                preserve_presentation_history,
            )

            try:
                import json as _json

                old_meta = _json.loads(old["meta"] or "{}")
            except Exception:
                old_meta = {}
            preserve_presentation_history(old_meta, doc)
            try:
                _store_required_doc_attachments(doc, self.s.data_dir)
            except Exception as e:  # noqa: BLE001
                return {
                    "status": "error",
                    "document_id": document_id,
                    "error": f"attachment_store_failed: {type(e).__name__}: {scrub_exception(e)}",
                }
            if doc.content_hash == old["content_hash"]:
                # 본문은 그대로지만, 재fetch 로 새로 수집된 본문 이미지를 로컬로 내려받아
                # 보존(외부 사이트/링크 삭제 대비, 사용자 요구)하고 meta 에 반영한 뒤
                # detail(가독 렌더)을 재생성한다 — 이미지/강조 백필 경로.
                # 그래프(엔티티)는 건드리지 않음(비파괴).
                from .pipeline import _download_doc_images, ensure_document_detail

                _download_doc_images(conn, doc, self.s.data_dir, kb_id=self.kb_id)
                dbm.update_document_meta(conn, document_id, doc.meta, kb_id=self.kb_id)
                imgs = (doc.meta or {}).get("images")
                if client_staging or str(old["extraction_status"] or "extracted") == "pending":
                    return {"status": "nochange", "document_id": document_id,
                            "old_len": old_len, "new_len": len(doc.raw_text),
                            "detail_updated": False,
                            "images": len(imgs or [])}
                fmt = format or "adoc"
                detail_updated = ensure_document_detail(
                    conn, self.provider, doc, force=True, format=fmt, kb_id=self.kb_id,
                    settings=self.s)
                return {"status": "nochange", "document_id": document_id,
                        "old_len": old_len, "new_len": len(doc.raw_text),
                        "detail_updated": detail_updated,
                        "images": len(imgs or [])}

            # watch 대상이면 변경 '전' 원문을 스냅샷으로 보존(시계열 — 벤치/순위 추세 살림,
            # 데이터 보존 협약) + 내용이 바뀌었으니 다시 봐야 함 → unseen. 그래프(엔티티)는
            # 아래 in-place 갱신으로 최신만 유지, 과거 상태는 스냅샷에만 남는다.
            if old["watch_enabled"] == 1:
                import time as _time
                dbm.save_document_snapshot(
                    conn, document_id, captured_at=_time.time(),
                    content_hash=old["content_hash"], title=old["title"],
                    raw_text=old["raw_text"], kb_id=self.kb_id)
                dbm.set_document_seen(conn, document_id, seen=False, kb_id=self.kb_id)
            # 내용이 바뀌었으니 새 이미지 후보도 로컬로 내려받아 doc.meta 에 반영(사용자 요구).
            from .pipeline import _download_doc_images

            _download_doc_images(conn, doc, self.s.data_dir, kb_id=self.kb_id)
            if client_staging:
                if doc.meta is None:
                    doc.meta = {}
                doc.meta["renditions_stale"] = True
            # 같은 id 로 갱신(신규가 아니라 복원이므로 sources 연결 유지). meta(이미지 포함) 보존.
            from ..translation.detect import resolve_content_language

            doc.lang = resolve_content_language(doc.lang, f"{doc.title or ''}\n{doc.raw_text or ''}", format="plain")
            dbm.update_document_content(
                conn, document_id, title=doc.title, raw_text=doc.raw_text,
                content_hash=doc.content_hash, fetched_at=doc.fetched_at,
                source_type=doc.source_type, partial=doc.partial, meta=doc.meta, kb_id=self.kb_id,
                extraction_status=("pending" if client_staging else None),
                raw_chars=len(doc.raw_text or ""),
                clear_claim=True,
                lang=doc.lang)
            if not client_staging:
                from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES
                from ..store import document_renditions as renditions_store

                for template in ADDITIONAL_RENDITION_TEMPLATES:
                    renditions_store.delete_additional(conn, document_id, self.kb_id, template)
                conn.commit()
            try:
                from ..store.raw import save_artifact

                save_artifact(self.s.data_dir, document_id, doc.raw_text)
            except Exception:  # noqa: BLE001
                pass
            if client_staging:
                return {"status": "staged", "document_id": document_id,
                        "old_len": old_len, "new_len": len(doc.raw_text)}

            fmt = format or "adoc"
            report = IngestReport(document_id=document_id)
            try:
                ok, err = extract_resolve_store(
                    conn, self.provider, vstore, doc, report, format=fmt,
                    on_progress=on_progress, kb_id=self.kb_id, settings=self.s, is_revision=True, classify_watch=False)
            except ProviderPolicyError as e:
                ok, err = False, error_text(e)
            if not ok:
                return {"status": "error", "document_id": document_id, "error": err}
            dbm.mark_document_extraction_status(conn, document_id, "extracted", kb_id=self.kb_id, clear_claim=True)
            return {"status": "done", "document_id": document_id,
                    "old_len": old_len, "new_len": len(doc.raw_text),
                    "entities_created": report.entities_created,
                    "entities_linked": report.entities_linked}
        finally:
            conn.close()

    @_service_job()
    def run_refresh_queue(
        self,
        *,
        limit: int = 0,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> list[dict]:
        """대기열의 pending 항목을 처리. 각 결과로 큐 상태 갱신. 결과 리스트 반환."""
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        rows = dbm.pending_refresh(conn, limit=limit, kb_id=self.kb_id)
        conn.close()
        out = []
        for idx, row in enumerate(rows, 1):
            did = row["document_id"]
            payload = row["payload"]
            with _item_context(reporter, on_progress, idx, f"refresh#{row['id']}:{did}", title=f"갱신 ({did})", url=payload) as step_cb:
                res = self.refresh_document(did, payload, on_progress=step_cb)
                conn2 = dbm.connect(self.s.db_file)
                try:
                    st = res["status"] if res["status"] in ("done", "nochange") else "error"
                    dbm.update_refresh(
                        conn2, row["id"], status=st, error=_scrub_optional(res.get("error")), kb_id=self.kb_id)
                finally:
                    conn2.close()
                out.append({**res, "queue_id": row["id"]})
        return out

    def enqueue_due_watch(self, *, limit: int = 0) -> int:
        """[주기 재확인] 재크롤할 때가 된 watch 문서를 refresh 큐에 등록(reason='watch').

        watch_due = enabled=1 AND (last_watched_at NULL 또는 now-last >= interval). 등록 후 last_watched_at=now 로 갱신해 다음 due 를 미룬다(큐 대기 중 중복은 enqueue_refresh 의 document_id UNIQUE 가 막음). 처리(refresh_document)는 run_refresh_queue 가 하며, watch 문서가 변했으면 거기서 스냅샷 보존 + unseen. 신규 등록 건수 반환."""
        import time

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            now = time.time()
            default_iv = self.s.watch_interval_days * 86400
            rows = dbm.watch_due_documents(conn, now, default_interval=default_iv, limit=limit, kb_id=self.kb_id)
            n = 0
            for r in rows:
                if dbm.enqueue_refresh(conn, document_id=r["id"], payload=r["url"],
                                       reason="watch", kb_id=self.kb_id):
                    n += 1
                dbm.mark_document_watched(conn, r["id"], now, kb_id=self.kb_id)
            return n
        finally:
            conn.close()

    def mark_thin_for_refresh(
        self, *, max_len: int = 300, host: str | None = None, reason: str = "thin",
        include_partial: bool = False,
    ) -> int:
        """본문 빈약 문서를 갱신 대상으로 등록. 등록(신규+되살림) 건수 반환.

        include_partial=True 면 구버전 partial 노드('x.com post' 등)도 재fetch 대상.
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            rows = dbm.thin_documents(
                conn, max_len=max_len, host=host, include_partial=include_partial, kb_id=self.kb_id)
            n = 0
            for r in rows:
                payload = r["url"]
                if not payload:
                    continue  # url 없는 순수 텍스트는 재fetch 불가 → 스킵
                dbm.enqueue_refresh(conn, document_id=r["id"], payload=payload, reason=reason, kb_id=self.kb_id)
                n += 1
            return n
        finally:
            conn.close()

    def mark_all_for_image_backfill(self, *, limit: int = 0) -> int:
        """본문 이미지가 없는(이미지 수집 이전 적재) 문서를 재fetch 대상으로 등록.

        기존 claire_refresh 컨테이너(주기·소량 처리)가 큐를 **며칠에 걸쳐 천천히** 드레인 하며 각 문서를 재fetch → 이미지 수집 + detail(마크다운/강조) 재생성한다. 본문이 안 바뀐 문서는 그래프 불변(비파괴), 바뀐 문서만 재추출(refresh 본래 동작). 등록 수 반환.
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            ids = dbm.documents_missing_images(conn, limit=limit, kb_id=self.kb_id)
            n = 0
            for did in ids:
                row = dbm.get_document_row(conn, did, kb_id=self.kb_id)
                if not row or not row["url"]:
                    continue
                dbm.enqueue_refresh(conn, document_id=did, payload=row["url"],
                                    reason="image-backfill", kb_id=self.kb_id)
                n += 1
            return n
        finally:
            conn.close()

    @_service_job()
    def reextract_all(
        self,
        *,
        rebuild: bool = True,
        limit: int = 0,
        format: str | None = None,
        tables_only: bool = False,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> dict:
        """저장된 raw_text 로 전체 문서를 재추출(프롬프트 변경 반영 — 예: 한글화, 표 보존).

        tables_only=True: raw_text 에 표(Table)가 포함된 문서만 선별하여 재추출. rebuild=True: 먼저 그래프(엔티티/관계/임베딩/추출)를 비우고 처음부터 재구축한다. _merge 는 observations 를 *추가*하므로, 비우지 않으면 기존(영문)+신규(한글)가 섞인다. documents·raw_inbox·artifact 는 보존하므로 입력은 그대로. **파괴적**이므로 호출자가 서비스 정지와 복구 계획을 책임진다. 문서당 Gemini 1회(quota). 오래된 문서부터(원래 적재 순서에 가깝게) 처리해 first-seen canonical 수렴을 원래와 맞춘다.
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
        fmt = format or "adoc"
        try:
            if tables_only:
                table_docs = dbm.documents_with_tables(conn, limit=limit, check_detail=False, kb_id=self.kb_id)
                ids = [d["id"] for d in table_docs][::-1]
            else:
                rows = dbm.documents_timeline(conn, limit or 1000000, kb_id=self.kb_id)
                ids = [r["id"] for r in rows if (r["extraction_status"] if "extraction_status" in r.keys() else "extracted") != "pending"][::-1]  # oldest first
                if limit:
                    ids = ids[:limit]
            if rebuild:
                dbm.reset_graph(conn, kb_id=self.kb_id)
            out = {"docs": 0, "ok": 0, "failed": 0, "errors": []}
            for idx, did in enumerate(ids, 1):
                doc = dbm.get_document(conn, did, kb_id=self.kb_id)
                if doc is None:
                    continue
                out["docs"] += 1
                report = IngestReport(document_id=did)
                with _item_context(reporter, on_progress, idx, did, title=doc.title or "", url=doc.canonical_url or doc.url or "") as step_cb:
                    try:
                        ok, err = extract_resolve_store(
                            conn, self.provider, vstore, doc, report,
                            format=fmt, on_progress=step_cb, kb_id=self.kb_id, settings=self.s, is_revision=True, classify_watch=False)
                    except ProviderPolicyError as e:
                        ok, err = False, error_text(e)
                    if ok:
                        out["ok"] += 1
                    else:
                        out["failed"] += 1
                        out["errors"].append({"document_id": did, "error": err})
            return out
        finally:
            conn.close()

    @_service_job()
    def run_rendition_job(self, job_id: int) -> dict[str, Any]:
        """Execute one queued ``rendition_jobs`` row inside ``active_job(kind='rendition')`` and persist result/errors."""
        from ..store import document_renditions as renditions_store
        from ..store import rendition_jobs as rj_store
        from .active import active_job, clear_job_cancel_request, get_job_cancel_request
        from .pipeline import render_additional_rendition

        tlabel = self.get_theme_label()
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            job = rj_store.get_job(conn, int(job_id))
            if job is None or job.kb_id != self.kb_id:
                raise LookupError(f"rendition job {job_id} not found")
            if job.status == "cancelled":
                return {"template": job.template, "state": "failed", "error": "cancelled_by_user", "job_id": job.id}
            if job.status == "done":
                return {"template": job.template, "state": "existing", "error": "", "job_id": job.id}
            if not job.document_id:
                rj_store.mark_error(conn, job.id, "no_document")
                conn.commit()
                return {"template": job.template, "state": "failed", "error": "no_document", "job_id": job.id}
            doc_id = job.document_id
            row = dbm.get_document_row(conn, doc_id, kb_id=self.kb_id)
            doc = dbm.get_document(conn, doc_id, kb_id=self.kb_id) if row is not None else None
            if row is None or doc is None:
                rj_store.mark_error(conn, job.id, "document_not_found")
                conn.commit()
                raise LookupError(doc_id)
            if (row["extraction_status"] or "extracted") == "pending":
                rj_store.mark_error(conn, job.id, "the document waits for an agent client")
                conn.commit()
                raise ValueError("the document waits for an agent client")
            have = {r.template for r in renditions_store.list_renditions(conn, doc_id, self.kb_id)}
            if job.template in have:
                rj_store.mark_done(conn, job.id)
                conn.commit()
                return {"template": job.template, "state": "existing", "error": "", "job_id": job.id}

            rj_store.mark_running(conn, job.id)
            conn.commit()
            with active_job(
                self.s.data_dir,
                kind="rendition",
                payload=doc.url or doc.title or doc.id,
                kb_id=self.kb_id,
                theme_label=tlabel,
                doc_id=doc.id,
                title=doc.title or doc.id,
                source=job.source or "web",
                account_id=getattr(self, "account_id", None),
                inbox_id=job.parent_inbox_id,
                rendition_job_id=job.id,
                template=job.template,
            ) as job_handle:
                if get_job_cancel_request(self.s.data_dir, job_handle.job_id) is not None:
                    rj_store.mark_cancelled(conn, job.id)
                    conn.commit()
                    job_handle.update(stage="cancelled", msg="사용자 요청으로 취소됨")
                    clear_job_cancel_request(self.s.data_dir, job_handle.job_id)
                    return {"template": job.template, "state": "failed", "error": "cancelled_by_user", "job_id": job.id}

                errors: list[str] = []
                ok = render_additional_rendition(
                    conn,
                    self.provider,
                    doc,
                    template=job.template,
                    kb_id=self.kb_id,
                    effort=job.effort,
                    settings=self.s,
                    out_error=errors,
                )
                if get_job_cancel_request(self.s.data_dir, job_handle.job_id) is not None:
                    if ok:
                        renditions_store.delete_additional(conn, doc.id, self.kb_id, job.template)
                    rj_store.mark_cancelled(conn, job.id)
                    conn.commit()
                    job_handle.update(stage="cancelled", msg="사용자 요청으로 취소됨")
                    clear_job_cancel_request(self.s.data_dir, job_handle.job_id)
                    return {"template": job.template, "state": "failed", "error": "cancelled_by_user", "job_id": job.id}
                if ok:
                    rj_store.mark_done(conn, job.id)
                    conn.commit()
                    job_handle.update(stage="done", msg=f"{job.template} 정리본 생성 완료")
                    return {"template": job.template, "state": "made", "error": "", "job_id": job.id}

                safe_err = scrub_text(errors[0] if errors else "model error")
                rj_store.mark_error(conn, job.id, safe_err)
                conn.commit()
                job_handle.update(stage="error", msg=safe_err)
                return {"template": job.template, "state": "failed", "error": safe_err, "job_id": job.id}
        finally:
            conn.close()

    @_service_job()
    def add_renditions(
        self,
        document_id: str,
        templates: list[str],
        *,
        effort: str | None = None,
        source: str = "api",
        parent_inbox_id: int | None = None,
    ) -> list[dict[str, str]]:
        """Make the renditions of ``templates`` that the document does not have, with the server API, from its stored raw text (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rules 1 to 3). Each template is ``concise`` or ``academic``; the 대표 정리본 comes from the ingest.

        One item for each template, in the given order: ``{"template", "state", "error"}``; ``state`` is ``made``, ``existing`` (the document had it), or ``failed``. ``LookupError`` for an unknown document; ``ValueError`` for a template outside the set and for a document that waits for an agent client.
        """
        from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES
        from ..store import document_renditions as renditions_store
        from ..store import rendition_jobs as rj_store

        unknown = [t for t in templates if t not in ADDITIONAL_RENDITION_TEMPLATES]
        if unknown or len(set(templates)) != len(templates):
            raise ValueError(f"invalid rendition templates: {templates}")
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        job_ids: list[tuple[str, int | None]] = []
        try:
            row = dbm.get_document_row(conn, document_id, kb_id=self.kb_id)
            doc = dbm.get_document(conn, document_id, kb_id=self.kb_id) if row is not None else None
            if row is None or doc is None:
                raise LookupError(document_id)
            if (row["extraction_status"] or "extracted") == "pending":
                raise ValueError("the document waits for an agent client")
            have = {r.template for r in renditions_store.list_renditions(conn, document_id, self.kb_id)}
            for template in templates:
                if template in have:
                    job_ids.append((template, None))
                    continue
                jid, _ = rj_store.create_or_get_queued_job(
                    conn,
                    kb_id=self.kb_id,
                    document_id=document_id,
                    template=template,
                    effort=effort,
                    source=source,
                    parent_inbox_id=parent_inbox_id,
                )
                job_ids.append((template, jid))
            conn.commit()
        finally:
            conn.close()

        out: list[dict[str, str]] = []
        for template, jid in job_ids:
            if jid is None:
                out.append({"template": template, "state": "existing", "error": ""})
                continue
            res = self.run_rendition_job(jid)
            out.append({"template": template, "state": str(res.get("state") or "failed"), "error": str(res.get("error") or "")})
        return out

    @_service_job()
    def backfill_details(
        self,
        *,
        limit: int = 0,
        force: bool = False,
        format: str | None = None,
        tables_only: bool = False,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> dict:
        """detail(가독 렌더)이 없거나 포맷이 다른 기존 문서를 채운다 — **비파괴적**.

        tables_only=True: raw_text 또는 detail 에 표(Table)가 포함된 문서만 선별 백필. 그래프(엔티티/관계)를 건드리지 않고 documents.detail 컬럼만 채우므로 reextract 의 reset_graph/rebuild 가 불필요(advisor). 문서당 Gemini 1회(quota). force=True 면 이미 있는 detail 도 재생성. 반환: {docs, ok, skipped}."""
        from .pipeline import ensure_document_detail

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        fmt = format or "adoc"
        try:
            if tables_only:
                table_docs = dbm.documents_with_tables(conn, limit=limit, check_detail=True, kb_id=self.kb_id)
                ids = [d["id"] for d in table_docs]
            elif force:
                ids = [r["id"] for r in dbm.documents_timeline(conn, limit or 1000000, kb_id=self.kb_id)]
                if limit:
                    ids = ids[:limit]
            else:
                ids = dbm.documents_needing_detail_format(conn, fmt, limit, kb_id=self.kb_id)
            out = {"docs": len(ids), "ok": 0, "skipped": 0}
            for idx, did in enumerate(ids, 1):
                doc = dbm.get_document(conn, did, kb_id=self.kb_id)
                if doc is None:
                    out["skipped"] += 1
                    continue
                with _item_context(reporter, on_progress, idx, did, title=doc.title or "", url=doc.canonical_url or doc.url or "") as step_cb:
                    step_cb("가독 상세(detail) 렌더링 생성 중", f"format={fmt}")
                    if ensure_document_detail(
                        conn, self.provider, doc, force=force or tables_only, format=fmt
                    ):
                        out["ok"] += 1
                    else:
                        out["skipped"] += 1
            return out
        finally:
            conn.close()

    @_service_job()
    def backfill_summaries(
        self,
        *,
        limit: int = 0,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> dict:
        """extractions 에 요약이 비어있거나 누락된 기존 문서의 요약을 채운다 — **비파괴적**."""
        import json as _json

        from ..extract.prompts import PROMPT_VERSION, clean_plain_summary, is_corrupted_summary

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            rows = dbm.documents_timeline(conn, limit or 1000000, kb_id=self.kb_id)
            out = {"docs": len(rows), "filled": 0, "already_had": 0}
            for idx, r in enumerate(rows, 1):
                did = r["id"]
                doc = dbm.get_document(conn, did, kb_id=self.kb_id)
                title = doc.title if doc else ""
                with _item_context(reporter, on_progress, idx, did, title=title) as step_cb:
                    ext = conn.execute(
                        "SELECT id, raw_response, provider, model, prompt_version FROM extractions WHERE document_id=? ORDER BY id DESC LIMIT 1",
                        (did,),
                    ).fetchone()
                    existing_summary = None
                    raw_is_dict_json = False
                    if ext and ext["raw_response"]:
                        raw_str = (ext["raw_response"] or "").strip()
                        try:
                            parsed_raw = _json.loads(raw_str)
                            if isinstance(parsed_raw, dict):
                                existing_summary = parsed_raw.get("summary")
                                raw_is_dict_json = True
                            elif isinstance(parsed_raw, str):
                                existing_summary = parsed_raw
                        except Exception:
                            if raw_str and not raw_str.startswith("{") and not raw_str.startswith("["):
                                existing_summary = raw_str
                            else:
                                existing_summary = None
                    if existing_summary and existing_summary.strip():
                        cleaned = clean_plain_summary(existing_summary)
                        # 손상된 서식이나 평문 raw_response 였던 경우 정규 JSON 객체로 정규화
                        if not raw_is_dict_json or (is_corrupted_summary(existing_summary) and cleaned != existing_summary.strip()):
                            if ext:
                                try:
                                    data = _json.loads(ext["raw_response"]) if raw_is_dict_json else {}
                                except Exception:
                                    data = {}
                                data["summary"] = cleaned
                                new_raw = _json.dumps(data, ensure_ascii=False)
                                conn.execute("UPDATE extractions SET raw_response=? WHERE id=?", (new_raw, ext["id"]))
                                from ..translation.detect import compatible_meta_lang, detect_language

                                meta_lang = doc.meta.get("lang") if doc and isinstance(doc.meta, dict) and isinstance(doc.meta.get("lang"), str) else None
                                dbm.set_document_summary_lang(conn, did, detect_language(cleaned, format="plain") or compatible_meta_lang(cleaned, meta_lang), kb_id=self.kb_id, commit=False)
                                conn.commit()
                                step_cb("초록 정규화 및 저장 완료")
                                out["filled"] += 1
                                continue
                        out["already_had"] += 1
                        continue

                    # summary 가 없으면 LLM 추출 시도 (임의 조작 텍스트 금지)
                    step_cb("초록 추출 및 보강 중")
                    summary = dbm.latest_extraction_summary(conn, did, kb_id=self.kb_id)
                    if not summary or not summary.strip():
                        if doc and self.provider and getattr(self.provider, "name", "") not in ("fallback", "mock"):
                            try:
                                ext_res = self.provider.extract(doc)
                                summary = clean_plain_summary(ext_res.summary)
                            except Exception:
                                summary = ""
                        elif doc and self.provider and getattr(self.provider, "name", "") == "mock":
                            summary = f"[mock] {doc.title or did}"
                        else:
                            summary = ""
                    else:
                        summary = clean_plain_summary(summary)

                    if not summary or not summary.strip():
                        continue

                    if ext:
                        # 기존 extractions raw_response 갱신
                        try:
                            data = _json.loads(ext["raw_response"])
                        except Exception:
                            data = {}
                        data["summary"] = summary
                        new_raw = _json.dumps(data, ensure_ascii=False)
                        conn.execute("UPDATE extractions SET raw_response=? WHERE id=?", (new_raw, ext["id"]))
                        from ..translation.detect import compatible_meta_lang, detect_language

                        meta_lang = doc.meta.get("lang") if doc and isinstance(doc.meta, dict) and isinstance(doc.meta.get("lang"), str) else None
                        dbm.set_document_summary_lang(conn, did, detect_language(summary, format="plain") or compatible_meta_lang(summary, meta_lang), kb_id=self.kb_id, commit=False)
                        conn.commit()
                        out["filled"] += 1
                    else:
                        # extractions 레코드 신규 삽입
                        data = {"summary": summary, "key_claims": [], "entities": [], "relations": []}
                        new_raw = _json.dumps(data, ensure_ascii=False)
                        dbm.log_extraction(
                            conn, document_id=did, provider=getattr(self.provider, "name", "backfill"),
                            model=getattr(self.provider, "model", "fallback"), prompt_version=PROMPT_VERSION,
                            raw_response=new_raw,
                            kb_id=self.kb_id,
                        )
                        from ..translation.detect import compatible_meta_lang, detect_language

                        meta_lang = doc.meta.get("lang") if doc and isinstance(doc.meta, dict) and isinstance(doc.meta.get("lang"), str) else None
                        dbm.set_document_summary_lang(conn, did, detect_language(summary, format="plain") or compatible_meta_lang(summary, meta_lang), kb_id=self.kb_id, commit=True)
                        out["filled"] += 1
            return out
        finally:
            conn.close()

    @_service_job()
    def judge_worldviews(self, *, document_ids: Sequence[str] | None = None, all_unjudged: bool = False, on_progress: Callable[[int, int, str], None] | None = None) -> dict[str, Any]:
        """Judge the worldview of the stored extractions of documents of this personal knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14, ``worldview_judgement.judge_documents``).

        The caller selects the documents: ``document_ids``, or ``all_unjudged`` for each document of ``worldview_judgement.list_unjudged_documents``; one of the two, else ``ValueError``. The run uses ``self.provider``: the provider, the keys, the usage hooks, and the budget of the account, as a regeneration. It is a job of the job view (``kind = "worldview_judgement"``); a cancel request of the job stops it before the next document. ``LookupError`` for one given document that is not in the knowledge base; ``WorldviewJudgementRefused`` for a shared knowledge base. A ``ProviderPolicyError`` before the first judged document is raised; after it, the result has ``stopped_reason``.
        """
        from . import worldview_judgement as wj
        from .active import active_job, clear_job_cancel_request, get_job_cancel_request

        if all_unjudged == bool(document_ids):
            raise ValueError("select document_ids or all_unjudged, and not both")
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            wj.require_personal_kb(conn, self.kb_id)
            targets = wj.list_unjudged_documents(conn, self.kb_id) if all_unjudged else list(dict.fromkeys(str(d) for d in document_ids or ()))
            if not all_unjudged and len(targets) == 1 and dbm.get_document_row(conn, targets[0], kb_id=self.kb_id) is None:
                raise LookupError(targets[0])
            if not targets:
                return wj.JudgementRun(kb_id=self.kb_id).to_dict()
            first = dbm.get_document(conn, targets[0], kb_id=self.kb_id)
            first_title = (first.title if first is not None else None) or targets[0]
            title = first_title if len(targets) == 1 else f"{first_title} (+{len(targets) - 1})"
            with active_job(self.s.data_dir, kind="worldview_judgement", payload=title, kb_id=self.kb_id, theme_label=self.get_theme_label(), doc_id=targets[0] if len(targets) == 1 else None, title=title, account_id=self.account_id) as job_handle:

                def _cancelled() -> bool:
                    return get_job_cancel_request(self.s.data_dir, job_handle.job_id) is not None

                def _progress(position: int, total: int, document_id: str) -> None:
                    job_handle.update(stage="extract", msg=f"[{position}/{total}] {document_id}")
                    if on_progress is not None:
                        on_progress(position, total, document_id)

                run = wj.judge_documents(conn, kb_id=self.kb_id, document_ids=targets, provider=self.provider, cancel_check=_cancelled, on_progress=_progress)
                if run.cancelled:
                    job_handle.update(stage="cancelled", msg="사용자 요청으로 취소됨")
                    clear_job_cancel_request(self.s.data_dir, job_handle.job_id)
                else:
                    counts = run.counts()
                    job_handle.update(stage="done", msg=f"{counts[wj.STATUS_JUDGED] + counts[wj.STATUS_PARTLY_JUDGED]}/{len(targets)}")
            if run.stop_error is not None and not any(item.status in (wj.STATUS_JUDGED, wj.STATUS_PARTLY_JUDGED, wj.STATUS_GRAPH_UPDATED) for item in run.documents):
                raise run.stop_error
            return run.to_dict()
        finally:
            conn.close()

    @_service_job()
    def regenerate_components(
        self,
        *,
        target: str | None = None,
        token: str | None = None,
        doc_id: str | None = None,
        summary: bool = False,
        detail: bool = False,
        graph: bool = False,
        graph_only: bool = False,
        reset_graph: bool = False,
        all_components: bool = False,
        corrupted_summary: bool = False,
        corrupted_detail: bool = False,
        missing_summary: bool = False,
        only_contradictions: bool = False,
        shared_kb_id: int | None = None,
        tables: bool = False,
        model: str | None = None,
        exclude_model: str | None = None,
        since: float | None = None,
        refetch: bool = False,
        refetch_full: bool = False,
        force: bool = False,
        effort: str | None = None,
        format: str | None = None,
        renditions: Sequence[str] | None = None,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> dict:
        """문서의 특정 컴포넌트(요약, 상세, 그래프 등)를 선별적으로 재생성(비파괴적/선택적 덮어쓰기).

        - target: URL (/p?s=token), 공유 토큰, 또는 document_id.
        - summary: True 면 요약만 LLM 재추출하여 extractions 갱신 (엔티티/관계 보존).
        - detail: True 면 가독 렌더 상세만 재컴파일/재생성.
        - all_components: True 면 요약과 상세 모두 재생성.
        - corrupted_summary: True 면 전체 DB에서 ADOC/마크업 문법이 잔존한 요약만 자동 탐지.
        - tables: True 면 원문(raw_text) 또는 상세(detail)에 표가 포함된 문서만 자동 탐지하여 일괄 대상 지정.
        - refetch: True 면 환경변수(raw_char_budget) 제한을 적용하여 원본 URL에서 웹 문서를 새로 스크랩 후 재생성.
        - refetch_full: True 면 환경변수 제한 없이 원문 전체 길이를 수집하여 본문 갱신 후 재생성.
        - only_contradictions: True limits targets to documents that back active contradiction groups or tagged propositions (or, with shared_kb_id, copies that back active contradictions or schema mismatches in shared_kb_id).
        - shared_kb_id: target root documents in self.kb_id that back active non-frozen contributions in this shared KB.
        - force: False(기본) 면 dry-run 진단만 수행하고 DB 변경 없음. True 면 실제 DB 덮어쓰기.
        - effort: LLM 사고/추론 레벨 (low, medium, high 등) 즉석 재정의.
        - renditions: the rendition templates to make again when the body is regenerated. ``None`` means the 대표 정리본 (``standard``) only. An additional template that the document does not have is skipped and reported (``정리본 추가`` makes new renditions). The full extraction (graph, all, refetch) always makes the 대표 정리본 again, so its list must contain ``standard``.
        """
        import json as _json
        import re as _re
        from ..extract.prompts import (
            ABSTRACT_MAX_CHARS,
            PROMPT_VERSION,
            clean_plain_summary,
            is_corrupted_summary,
            is_preface_summary,
        )
        from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE, RENDITION_TEMPLATE_IDS
        from ..extract.table_budget import extract_tables_from_text
        from .pipeline import ensure_document_detail

        # Fail-closed validation before any DB inspection or mutation.
        if graph_only and any((summary, detail, all_components, refetch, refetch_full, renditions)):
            raise ValueError("--graph-only cannot be combined with summary, detail, all, renditions, or refetch options")
        if reset_graph:
            if not (graph_only or graph or all_components):
                raise ValueError("--reset-graph requires --graph-only, --graph, or --all")
            if any((target, token, doc_id, corrupted_summary, corrupted_detail, missing_summary, only_contradictions, shared_kb_id is not None, tables, model is not None, exclude_model is not None, since is not None)):
                raise ValueError("--reset-graph rebuilds the full target KB and cannot be combined with single-document or partial filters")

        # Component defaults (summary is the default when no component is selected).
        do_refetch = bool(refetch or refetch_full)
        do_graph_only = bool(graph_only)
        do_graph = bool(graph or all_components or do_refetch or do_graph_only)
        do_summary = False if do_graph_only else bool(summary or all_components or do_graph)
        do_detail = False if do_graph_only else bool(detail or all_components or do_graph)
        if not do_summary and not do_detail and not do_graph:
            do_summary = True

        if renditions is None:
            selected_renditions: tuple[str, ...] = (PRIMARY_RENDITION_TEMPLATE,) if do_detail else ()
        else:
            unknown = [t for t in renditions if t not in RENDITION_TEMPLATE_IDS]
            if unknown:
                raise ValueError(f"invalid rendition templates: {unknown}")
            selected_renditions = tuple(t for t in RENDITION_TEMPLATE_IDS if t in renditions)
            if selected_renditions and not do_detail:
                raise ValueError("renditions require a component that regenerates the body (detail, graph, or all)")
            if do_detail and not selected_renditions:
                raise ValueError("select at least one rendition template to regenerate the body")
            if do_graph and PRIMARY_RENDITION_TEMPLATE not in selected_renditions:
                raise ValueError("graph, all, and refetch always make the 대표 정리본 again: renditions must contain 'standard'")
        regen_primary = PRIMARY_RENDITION_TEMPLATE in selected_renditions
        regen_additional = tuple(t for t in selected_renditions if t != PRIMARY_RENDITION_TEMPLATE)

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)

        def _is_corrupted_adoc(text: str | None) -> bool:
            return is_corrupted_summary(text)

        def _clean_summary(text: str | None) -> str:
            return clean_plain_summary(text)

        def _is_error_page(title: str | None, text: str | None) -> bool:
            t = (title or "").lower()
            txt = (text or "").lower()
            if any(p in t for p in ["privacy error", "your connection is not private", "net::err_"]):
                return True
            if any(p in txt for p in ["err_cert_authority_invalid", "err_cert_common_name_invalid", "net::err_cert_"]):
                return True
            return False

        def _documents_backing_contradictions(target_kb_id: int) -> set[str]:
            kb = int(target_kb_id)
            doc_ids: set[str] = set()
            active_prop_sql = """
                SELECT p.id
                FROM propositions p
                WHERE p.kb_id = ? AND p.superseded_at IS NULL AND (
                    p.contradiction_group_id IS NOT NULL
                    OR EXISTS (
                        SELECT 1
                        FROM contradiction_group_members cgm
                        JOIN contradiction_groups cg
                          ON cg.group_id = cgm.group_id AND cg.kb_id = cgm.kb_id
                        WHERE cgm.kb_id = p.kb_id AND cgm.proposition_id = p.id
                    )
                )
            """
            for row in conn.execute(
                f"""
                SELECT DISTINCT pe.document_id
                FROM proposition_evidence pe
                JOIN ({active_prop_sql}) ap ON ap.id = pe.proposition_id
                WHERE pe.kb_id = ? AND pe.document_id IS NOT NULL
                """,
                (kb, kb),
            ).fetchall():
                did = str(row[0] or "").strip()
                if did:
                    doc_ids.add(did)
            for row in conn.execute(
                f"""
                SELECT DISTINCT r.sources
                FROM relations r
                JOIN propositions p
                  ON p.kb_id = r.kb_id
                 AND p.subject_entity_id = r.source_id
                 AND p.predicate = r.type
                 AND p.object_entity_id = r.target_id
                JOIN ({active_prop_sql}) ap ON ap.id = p.id
                WHERE r.kb_id = ? AND r.superseded_at IS NULL AND p.superseded_at IS NULL AND r.sources IS NOT NULL
                """,
                (kb, kb),
            ).fetchall():
                try:
                    sources = _json.loads(row[0]) if isinstance(row[0], str) else row[0]
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(sources, list):
                    for item in sources:
                        if isinstance(item, str) and item.strip():
                            doc_ids.add(item.strip())
            if not doc_ids:
                return set()
            valid: set[str] = set()
            sorted_ids = sorted(doc_ids)
            for start in range(0, len(sorted_ids), 500):
                chunk = sorted_ids[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in conn.execute(
                    f"SELECT id FROM documents WHERE kb_id = ? AND COALESCE(extraction_status, 'extracted') != 'pending' AND id IN ({marks})",
                    (kb, *chunk),
                ).fetchall():
                    valid.add(str(row[0]))
            return valid

        def _shared_kb_root_targets(target_shared_kb_id: int) -> list[str]:
            rows = conn.execute(
                """
                SELECT document_id, root_document_id
                FROM kb_contributions
                WHERE kb_id = ?
                  AND state IN ('visible', 'hidden')
                  AND updates_frozen = 0
                  AND root_kb_id = ?
                  AND root_document_id IS NOT NULL
                ORDER BY public_id ASC
                """,
                (int(target_shared_kb_id), int(self.kb_id)),
            ).fetchall()
            if not rows:
                return []
            contra_docs = _documents_backing_contradictions(int(target_shared_kb_id)) if only_contradictions else None
            out: list[str] = []
            seen: set[str] = set()
            for row in rows:
                copy_doc_id = str(row["document_id"] or "").strip()
                root_doc_id = str(row["root_document_id"] or "").strip()
                if not root_doc_id or root_doc_id in seen:
                    continue
                if contra_docs is not None and copy_doc_id not in contra_docs:
                    continue
                seen.add(root_doc_id)
                out.append(root_doc_id)
            return out

        try:
            # 1. Resolve target document_id list
            target_ids: list[str] = []
            resolved_token = token
            reset_scope = dbm.inspect_graph_reset_scope(conn, self.kb_id) if reset_graph else None
            model_filter_active = model is not None or exclude_model is not None or since is not None
            audit_res: dict[str, Any] | None = None
            audit_by_doc: dict[str, dict[str, Any]] = {}

            if reset_graph:
                rows = dbm.documents_timeline(conn, 1000000, kb_id=self.kb_id)
                target_ids = [
                    r["id"]
                    for r in rows
                    if ((r["extraction_status"] or "extracted") if "extraction_status" in r.keys() else "extracted") != "pending"
                ][::-1]
            else:
                if target or token or doc_id:
                    matched = dbm.resolve_document_targets(
                        conn,
                        target=target,
                        token=token,
                        doc_id=doc_id,
                        kb_id=self.kb_id,
                    )
                    for m in matched:
                        if m["id"] not in target_ids:
                            target_ids.append(m["id"])

                # 대상이 특정되지 않고 tables, model/since 필터, corrupted_summary 이거나 전체 스캔인 경우
                audit_res = dbm.audit_document_models(
                    conn,
                    kb_id=self.kb_id,
                    model=model,
                    exclude_model=exclude_model,
                    since=since,
                ) if model_filter_active else None
                audit_by_doc = (
                    {item["document_id"]: item for item in audit_res["documents"]}
                    if audit_res is not None
                    else {}
                )

                if shared_kb_id is not None:
                    shared_targets = _shared_kb_root_targets(int(shared_kb_id))
                    if target or token or doc_id:
                        allowed_shared = set(shared_targets)
                        target_ids = [did for did in target_ids if did in allowed_shared]
                    else:
                        target_ids = shared_targets
                elif only_contradictions:
                    contra_targets = sorted(_documents_backing_contradictions(self.kb_id))
                    if target or token or doc_id:
                        allowed_contra = set(contra_targets)
                        target_ids = [did for did in target_ids if did in allowed_contra]
                    else:
                        target_ids = contra_targets
                elif tables:
                    table_docs = dbm.documents_with_tables(conn, limit=0, check_detail=True, kb_id=self.kb_id)
                    for td in table_docs:
                        did = td["id"]
                        if did not in target_ids:
                            target_ids.append(did)
                elif missing_summary:
                    rows = conn.execute(
                        "SELECT id FROM documents WHERE kb_id=? AND coalesce(extraction_status, 'extracted') != 'pending' ORDER BY id DESC",
                        (self.kb_id,),
                    ).fetchall()
                    for r in rows:
                        did = r["id"]
                        if did not in target_ids and dbm.latest_extraction_summary(conn, did, kb_id=self.kb_id) is None:
                            target_ids.append(did)
                elif model_filter_active and not target_ids and not target and not token and not doc_id:
                    assert audit_res is not None
                    target_ids = [item["document_id"] for item in audit_res["documents"]]
                elif not model_filter_active and (corrupted_summary or (not target_ids and not target and not token and not doc_id)):
                    rows = conn.execute(
                        "SELECT document_id, raw_response FROM extractions WHERE kb_id=? ORDER BY id DESC",
                        (self.kb_id,),
                    ).fetchall()
                    seen_docs: set[str] = set()
                    for r in rows:
                        did = r["document_id"]
                        if did in seen_docs:
                            continue
                        seen_docs.add(did)
                        raw_resp = r["raw_response"] or ""
                        try:
                            curr_summ = _json.loads(raw_resp).get("summary", "")
                        except Exception:
                            curr_summ = ""
                        if _is_corrupted_adoc(curr_summ) and did not in target_ids:
                            target_ids.append(did)

                if model_filter_active and target_ids and (target or token or doc_id or tables or missing_summary or only_contradictions or shared_kb_id is not None):
                    allowed_ids = set(audit_by_doc)
                    target_ids = [did for did in target_ids if did in allowed_ids]

            if not target_ids:
                error_msg = "No matching documents found."
                if shared_kb_id is not None and only_contradictions:
                    error_msg = "No root documents backing active contradictions in the target shared KB."
                elif shared_kb_id is not None:
                    error_msg = "No root documents with active non-frozen contributions in the target shared KB."
                elif only_contradictions:
                    error_msg = "No documents backing active contradictions detected in database."
                elif tables:
                    error_msg = "No documents containing tables detected in database."
                elif missing_summary:
                    error_msg = "No documents with missing summaries detected in database."
                elif model_filter_active:
                    error_msg = "No documents matching the specified model or time filter."
                elif not reset_graph and not target and not token and not doc_id:
                    error_msg = "No corrupted summaries detected in database."
                out_empty: dict[str, Any] = {
                    "dry_run": not force,
                    "graph_only": do_graph_only,
                    "reset_graph": bool(reset_graph),
                    "count": 0,
                    "targets": [],
                    "failed_count": 0,
                    "errors": [],
                    "error": error_msg,
                    "provider": getattr(self.provider, "name", "unknown"),
                    "model": getattr(self.provider, "model", "unknown"),
                    "effort": provider_effort(self.provider, "default"),
                    "effective_source": getattr(getattr(self, "provider_context", None), "source", "admin"),
                }
                if reset_scope is not None:
                    out_empty["reset_scope"] = reset_scope
                if audit_res is not None:
                    out_empty["model_counts"] = audit_res["model_counts"]
                    out_empty["total_documents"] = audit_res["total_documents"]
                    out_empty["mismatch_count"] = audit_res["mismatch_count"]
                return out_empty

            from contextlib import nullcontext
            from .active import active_job, increment_job_counts_for_decision, update_active_ingest
            from ..extract.provider import _progress_local, set_progress_callback

            job_cm = None
            if force:
                first_doc = dbm.get_document(conn, target_ids[0], kb_id=self.kb_id) if target_ids else None
                first_title = (first_doc.title if first_doc else None) or target or doc_id or "문서 재생성"
                clean_title = first_title if len(target_ids) <= 1 else f"{first_title} 외 {len(target_ids) - 1}건"
                primary_doc_id = target_ids[0] if len(target_ids) == 1 else None
                primary_payload = (
                    (first_doc.canonical_url or first_doc.url or target or doc_id or "")
                    if first_doc
                    else (target or doc_id or "")
                )
                kind = "reingest" if do_refetch else "regenerate"
                kb_id = self.kb_id
                theme_label = self.get_theme_label()

                job_cm = active_job(
                    self.s.data_dir,
                    kind=kind,
                    payload=primary_payload,
                    kb_id=kb_id,
                    theme_label=theme_label,
                    doc_id=primary_doc_id,
                    title=clean_title,
                    account_id=self.account_id,
                )

            orig_on_progress = on_progress
            if force:
                def _active_on_progress(stage: str, detail: str = "") -> None:
                    text = detail or stage
                    update_active_ingest(
                        self.s.data_dir,
                        stage=stage,
                        msg=text,
                        event={"stage": stage, "msg": text},
                    )
                    if orig_on_progress:
                        try:
                            orig_on_progress(stage, detail)
                        except Exception:
                            pass

                on_progress = _active_on_progress

            with (job_cm if job_cm is not None else nullcontext()) as job:
                prev_cb = getattr(_progress_local, "cb", None)
                if force:
                    def _active_progress_hook(msg: Any) -> None:
                        if isinstance(msg, dict):
                            stage = str(msg.get("stage") or "progress")
                            if stage == "decision":
                                dec = str(msg.get("decision") or "")
                                cur_counts = job.state.get("counts") if job is not None else None
                                update_active_ingest(
                                    self.s.data_dir,
                                    stage="resolve",
                                    event={
                                        "stage": "decision",
                                        "entity": str(msg.get("entity") or ""),
                                        "decision": dec,
                                        "candidate": msg.get("candidate"),
                                        "score": msg.get("score"),
                                        "reason": str(msg.get("reason") or ""),
                                    },
                                    counts=increment_job_counts_for_decision(cur_counts, dec),
                                )
                            elif msg.get("msg"):
                                text = str(msg.get("msg"))
                                update_active_ingest(
                                    self.s.data_dir,
                                    msg=text,
                                    stage=stage,
                                    event={"stage": stage, "msg": text},
                                )
                        elif msg:
                            text = str(msg)
                            cur_stage = str(job.state.get("stage") or "progress") if job is not None else "progress"
                            update_active_ingest(
                                self.s.data_dir,
                                msg=text,
                                event={"stage": cur_stage, "msg": text},
                            )
                        if prev_cb:
                            try:
                                prev_cb(msg)
                            except Exception:
                                pass

                    set_progress_callback(_active_progress_hook)

                try:
                    # 2. 각 대상에 대해 진단 (Dry-run) 또는 실행 (Force)
                    targets_info = []
                    old_effort = getattr(self.provider, "effort", None)
                    if effort:
                        validated_effort = validate_ingest_effort(self.s, effort, ctx=getattr(self, "provider_context", None), allow_mock_standard=True)
                        self.provider.effort = validated_effort

                    try:
                        checkpoint_path: str | None = None
                        reset_counts: dict[str, int] | None = None
                        preserved_bridges: list[dict[str, Any]] = []
                        bridges_restored: dict[str, int] | None = None
                        inbound_bridges: dict[str, int] | None = None
                        failed_count = 0
                        errors: list[dict[str, str]] = []
                        if force and reset_graph:
                            checkpoint_dest = Path(self.s.data_dir) / "backups" / f"pre_reset_graph_kb{self.kb_id}_{int(time.time())}.db"
                            if checkpoint_dest.exists():
                                checkpoint_dest = Path(self.s.data_dir) / "backups" / f"pre_reset_graph_kb{self.kb_id}_{time.time_ns()}.db"
                            dbm.checkpoint_database(self.s.db_file, checkpoint_dest)
                            checkpoint_path = str(checkpoint_dest)
                            preserved_bridges = layer_bridges.snapshot_preserved_outbound_bridges(conn, self.kb_id)
                            reset_counts = dbm.reset_graph_only(conn, self.kb_id) if do_graph_only else (dbm.reset_graph(conn, kb_id=self.kb_id) or dict(reset_scope or {}))

                        for idx, did in enumerate(target_ids, 1):
                            doc = dbm.get_document(conn, did, kb_id=self.kb_id)
                            if not doc:
                                continue

                            ext_row = conn.execute(
                                "SELECT provider, model, created_at, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
                                (did, self.kb_id),
                            ).fetchone()
                            raw_summ = ""
                            if ext_row and ext_row["raw_response"]:
                                try:
                                    raw_summ = _json.loads(ext_row["raw_response"]).get("summary", "")
                                except Exception:
                                    raw_summ = ""
                            curr_summary = dbm.latest_extraction_summary(conn, did, kb_id=self.kb_id) or ""
                            curr_detail = dbm.get_document_detail(conn, did, kb_id=self.kb_id) or ""
                            curr_fmt = dbm.get_document_detail_format(conn, did, kb_id=self.kb_id) or ""
                            is_corrupted = _is_corrupted_adoc(raw_summ) or _is_corrupted_adoc(curr_summary)
                            is_err = _is_error_page(doc.title, doc.raw_text) or _is_error_page(None, curr_summary)

                            _, raw_tables = extract_tables_from_text(doc.raw_text or "")
                            _, detail_tables = extract_tables_from_text(curr_detail)
                            total_tables = len(raw_tables) + len(detail_tables)
                            table_preview = ""
                            if raw_tables:
                                table_preview = raw_tables[0].strip()
                            elif detail_tables:
                                table_preview = detail_tables[0].strip()

                            doc_audit = audit_by_doc.get(did)
                            if doc_audit is not None:
                                curr_prov = doc_audit.get("extraction_provider")
                                curr_model = doc_audit.get("extraction_model")
                                ext_created_at = doc_audit.get("extraction_created_at")
                                lineage_models = list(doc_audit.get("lineage_models") or [])
                                lineage_mismatch = bool(doc_audit.get("lineage_mismatch"))
                                doc_source = doc_audit.get("source")
                                applied_effort = doc_audit.get("applied_effort")
                            else:
                                curr_prov = (ext_row["provider"] or None) if ext_row else None
                                curr_model = (ext_row["model"] or None) if ext_row else None
                                ext_created_at = float(ext_row["created_at"]) if ext_row and ext_row["created_at"] is not None else None
                                lineage_models = _extract_doc_lineage_models(doc.meta)
                                lineage_mismatch = bool(lineage_models and curr_model and any(m != curr_model for m in lineage_models))
                                inbox_row = conn.execute(
                                    "SELECT source FROM raw_inbox WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
                                    (did, self.kb_id),
                                ).fetchone()
                                doc_source = inbox_row["source"] if inbox_row else None
                                applied_effort = (doc.meta or {}).get("applied_effort") if isinstance(doc.meta, dict) else None

                            info: dict = {
                                "document_id": did,
                                "kb_id": self.kb_id,
                                "title": doc.title or "(제목 없음)",
                                "canonical_url": doc.canonical_url,
                                "current_provider": curr_prov,
                                "current_model": curr_model,
                                "extraction_created_at": ext_created_at,
                                "applied_effort": applied_effort,
                                "lineage_models": lineage_models,
                                "lineage_mismatch": lineage_mismatch,
                                "source": doc_source,
                                "current_summary": curr_summary,
                                "summary_corrupted": is_corrupted,
                                "summary_preface": is_preface_summary(raw_summ) or is_preface_summary(curr_summary),
                                "is_error_page": is_err,
                                "current_detail_format": curr_fmt,
                                "total_tables": total_tables,
                                "raw_tables_count": len(raw_tables),
                                "detail_tables_count": len(detail_tables),
                                "table_preview": table_preview,
                                "actions": [],
                            }
                            if refetch_full:
                                info["actions"].append("refetch_full_content")
                            elif refetch:
                                info["actions"].append("refetch_content")
                            if do_graph_only:
                                info["actions"].append("extract_graph_only")
                            elif do_graph:
                                info["actions"].append("extract_and_link_graph_nodes")
                            if do_summary and not do_graph:
                                info["actions"].append("regenerate_summary")
                            if do_detail and regen_primary and not do_graph:
                                info["actions"].append("regenerate_detail")
                            if regen_additional:
                                from ..store import document_renditions as renditions_store

                                doc_additional = {r.template for r in renditions_store.list_renditions(conn, did, self.kb_id) if not r.primary}
                                rendition_plan = [{"template": tpl, "state": ("skipped_refetch" if do_refetch else "planned") if tpl in doc_additional else "missing"} for tpl in regen_additional]
                                info["rendition_plan"] = rendition_plan
                                for item in rendition_plan:
                                    if item["state"] == "planned":
                                        info["actions"].append(f"regenerate_rendition:{item['template']}")

                            if not force:
                                targets_info.append(info)
                                continue

                            # --- 실제 실행 (Force Overwrite) ---
                            with _item_context(
                                reporter,
                                on_progress,
                                idx,
                                did,
                                title=doc.title or "(제목 없음)",
                                url=doc.canonical_url or doc.url or "",
                            ) as step_cb:
                                if do_refetch:
                                    step_msg = (
                                        "원문 전체 재수집 (Refetching full content from source)..."
                                        if refetch_full
                                        else "원문 재수집 (Refetching from source)..."
                                    )
                                    step_cb(step_msg, doc.url or doc.canonical_url or "")
                                    fetch_payload = doc.url or doc.canonical_url
                                    if fetch_payload:
                                        from .pipeline import (
                                            _download_doc_images,
                                            _store_required_doc_attachments,
                                            preserve_presentation_history,
                                        )
                                        from ..store.raw import save_artifact

                                        try:
                                            require_http_source(fetch_payload)
                                            try:
                                                new_doc = default_fetch(fetch_payload, full_content=bool(refetch_full))
                                            except TypeError:
                                                new_doc = default_fetch(fetch_payload)
                                            new_doc.id = did
                                            preserve_presentation_history(doc.meta or {}, new_doc)
                                            _store_required_doc_attachments(
                                                new_doc, self.s.data_dir
                                            )
                                            _download_doc_images(conn, new_doc, self.s.data_dir)
                                            from ..translation.detect import resolve_content_language

                                            new_doc.lang = resolve_content_language(new_doc.lang, f"{new_doc.title or ''}\n{new_doc.raw_text or ''}", format="plain")
                                            dbm.update_document_content(
                                                conn,
                                                did,
                                                title=new_doc.title,
                                                raw_text=new_doc.raw_text,
                                                content_hash=new_doc.content_hash,
                                                fetched_at=new_doc.fetched_at,
                                                source_type=new_doc.source_type,
                                                partial=new_doc.partial,
                                                meta=new_doc.meta,
                                                kb_id=self.kb_id,
                                                lang=new_doc.lang,
                                            )
                                            from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES
                                            from ..store import document_renditions as renditions_store

                                            for template in ADDITIONAL_RENDITION_TEMPLATES:
                                                renditions_store.delete_additional(conn, did, self.kb_id, template)
                                            conn.commit()
                                            try:
                                                save_artifact(self.s.data_dir, did, new_doc.raw_text)
                                            except Exception:
                                                pass
                                            doc = new_doc
                                            info["refetched"] = True
                                            info["refetched_full"] = bool(refetch_full)
                                            info["title"] = new_doc.title or "(제목 없음)"
                                            info["new_len"] = len(new_doc.raw_text)
                                            info["source_type"] = new_doc.source_type
                                            if new_doc.source_type == "video":
                                                info["has_transcript"] = bool(new_doc.meta.get("has_transcript"))
                                                info["stt_error"] = new_doc.meta.get("stt_error")
                                        except Exception as e:
                                            info["refetch_error"] = str(e)

                                target_fmt = format or "adoc"
                                detail_succeeded = False

                                if do_graph:
                                    # 엔티티/노드 추출, 지식 그래프 해소/적재, 벡터 임베딩, 관계 적재
                                    from ..store.vectors import make_vector_store
                                    from .pipeline import IngestReport, extract_resolve_store

                                    vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
                                    report = IngestReport(document_id=did)
                                    # The old graph of the document is removed only after the LLM extraction is successful: a failed call keeps it.
                                    def _rollback_old_graph(did: str = did) -> None:
                                        dbm.rollback_document_graph_contributions(conn, [did], prune_orphans=True, kb_id=self.kb_id)

                                    try:
                                        ok, err = extract_resolve_store(
                                            conn,
                                            self.provider,
                                            vstore,
                                            doc,
                                            report,
                                            format=target_fmt,
                                            on_progress=step_cb,
                                            effort=effort,
                                            kb_id=self.kb_id,
                                            settings=self.s,
                                            before_store=None if reset_graph else _rollback_old_graph,
                                            graph_only=do_graph_only,
                                            full_content=bool(refetch_full) if do_refetch else True,
                                            is_revision=True,
                                            classify_watch=False,
                                        )
                                    except Exception as exc:  # noqa: BLE001
                                        ok, err = False, error_text(exc)
                                    if not ok:
                                        if conn.in_transaction:
                                            conn.rollback()
                                        err_msg = str(err or "extract_resolve_store failed")
                                        info["error"] = err_msg
                                        failed_count += 1
                                        errors.append({"document_id": did, "error": err_msg})
                                    else:
                                        info["new_summary"] = _clean_summary(report.summary)
                                        info["entities_created"] = report.entities_created
                                        info["entities_linked"] = report.entities_linked
                                        info["new_entity_names"] = report.new_entity_names
                                        info["linked_entity_names"] = report.linked_entity_names
                                        info["relations_added"] = report.relations_added
                                        if not do_graph_only:
                                            info["detail_format"] = target_fmt
                                        detail_succeeded = bool(report.detail_rendered)

                                        if not do_graph_only and self.s.auto_expand and self.s.expand_max > 0 and not doc.partial:
                                            dbm.enqueue_expand(conn, did, kb_id=self.kb_id)
                                        if shared_kb_id is not None:
                                            try:
                                                from ..collaboration import contributions

                                                rev_jobs = contributions.start_revisions(
                                                    conn,
                                                    Path(self.s.data_dir),
                                                    root_kb_id=self.kb_id,
                                                    root_document_id=did,
                                                    force_if_extraction_changed=True,
                                                )
                                                info["revision_jobs"] = len(rev_jobs)
                                            except Exception as rev_exc:  # noqa: BLE001 - keep regeneration loop running
                                                info["revision_error"] = scrub_text(error_text(rev_exc))
                                                logging.getLogger("claire.contributions").warning(
                                                    "revisions of document %s did not start after regenerate: %s: %s",
                                                    did,
                                                    type(rev_exc).__name__,
                                                    rev_exc,
                                                )
                                else:
                                    if do_summary:
                                        # 요약만 단독 재추출 (엔티티/관계 보존)
                                        sum_started = time.perf_counter()
                                        try:
                                            ext_kwargs: dict[str, Any] = {}
                                            if effort is not None and _accepts_kwarg(self.provider.extract, "effort"):
                                                ext_kwargs["effort"] = effort
                                            ext_fn_regen: Any = self.provider.extract
                                            extract_res = ext_fn_regen(doc, None, **ext_kwargs)
                                        except TypeError:
                                            try:
                                                extract_res = self.provider.extract(doc, None)
                                            except TypeError:
                                                extract_res = self.provider.extract(doc)
                                        sum_ms = (time.perf_counter() - sum_started) * 1000.0
                                        new_summary = _clean_summary(extract_res.summary)
                                        if len(new_summary) > ABSTRACT_MAX_CHARS:
                                            new_summary, _ = _condense_overlong_summary(
                                                self.provider,
                                                new_summary,
                                                max_chars=ABSTRACT_MAX_CHARS,
                                                effort=effort,
                                            )
                                            sum_ms = (time.perf_counter() - sum_started) * 1000.0
                                        info["new_summary"] = new_summary

                                        # extractions 테이블 in-place 갱신
                                        ext_row = conn.execute(
                                            "SELECT id, raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
                                            (did, self.kb_id),
                                        ).fetchone()
                                        if ext_row:
                                            try:
                                                data = _json.loads(ext_row["raw_response"] or "{}")
                                            except Exception:
                                                data = {}
                                            data["summary"] = new_summary
                                            new_raw = _json.dumps(data, ensure_ascii=False)
                                            conn.execute(
                                                "UPDATE extractions SET raw_response=? WHERE id=?",
                                                (new_raw, ext_row["id"]),
                                            )
                                        else:
                                            data = {"summary": new_summary, "key_claims": [], "entities": [], "relations": []}
                                            new_raw = _json.dumps(data, ensure_ascii=False)
                                            dbm.log_extraction(
                                                conn,
                                                document_id=did,
                                                provider=getattr(self.provider, "name", "regenerate"),
                                                model=getattr(self.provider, "model", "fallback"),
                                                prompt_version=PROMPT_VERSION,
                                                raw_response=new_raw,
                                                kb_id=self.kb_id,
                                            )
                                        _update_standalone_stage_lineage(
                                            conn,
                                            doc,
                                            self.provider,
                                            stage="summarize",
                                            slot="summarize",
                                            effort=effort,
                                            status="ok" if new_summary else "empty",
                                            duration_ms=sum_ms,
                                            kb_id=self.kb_id,
                                        )
                                        from ..translation.detect import compatible_meta_lang, detect_language

                                        meta_lang = doc.meta.get("lang") if isinstance(doc.meta, dict) and isinstance(doc.meta.get("lang"), str) else None
                                        sum_lang = (detect_language(new_summary, format="plain") or compatible_meta_lang(new_summary, meta_lang)) if (new_summary or "").strip() else None
                                        dbm.set_document_summary_lang(conn, did, sum_lang, kb_id=self.kb_id, commit=False)
                                        conn.commit()

                                    if do_detail and regen_primary:
                                        step_cb("가독 상세(detail) 렌더링 생성 중...", f"format={target_fmt}")
                                        detail_err_box: list[str] = []
                                        detail_started = time.perf_counter()
                                        detail_ok = ensure_document_detail(
                                            conn,
                                            self.provider,
                                            doc,
                                            force=True,
                                            format=target_fmt,
                                            effort=effort,
                                            out_error=detail_err_box,
                                            kb_id=self.kb_id,
                                            settings=self.s,
                                        )
                                        detail_ms = (time.perf_counter() - detail_started) * 1000.0
                                        _update_standalone_stage_lineage(
                                            conn,
                                            doc,
                                            self.provider,
                                            stage="render_detail",
                                            slot="render_detail",
                                            effort=effort,
                                            status="ok" if detail_ok else "error",
                                            duration_ms=detail_ms,
                                            kb_id=self.kb_id,
                                            detail=(detail_err_box[0][:240] if (not detail_ok and detail_err_box) else ""),
                                        )
                                        conn.commit()
                                        if detail_ok:
                                            info["detail_format"] = target_fmt
                                            detail_succeeded = True
                                        else:
                                            err_detail = detail_err_box[0] if detail_err_box else "타임아웃 또는 모델 오류"
                                            info["detail_error"] = f"가독 상세(detail) 생성 실패 ({err_detail})"
                                            if not (do_summary and info.get("new_summary")):
                                                info["error"] = info["detail_error"]

                                if regen_additional:
                                    from .pipeline import render_additional_rendition

                                    # The additional renditions follow a successful 대표 정리본 when it is selected; a refetch removes them as stale (O29).
                                    primary_ok = detail_succeeded or not regen_primary
                                    rendition_results: list[dict[str, str]] = []
                                    for item in info.get("rendition_plan") or []:
                                        tpl = item["template"]
                                        if item["state"] != "planned":
                                            rendition_results.append({"template": tpl, "state": item["state"], "error": ""})
                                            continue
                                        if not primary_ok:
                                            rendition_results.append({"template": tpl, "state": "skipped_primary_failed", "error": ""})
                                            continue
                                        if not regen_primary:
                                            step_cb("정리본 재생성 중...", f"template={tpl}")
                                        r_errors: list[str] = []
                                        r_ok = render_additional_rendition(conn, self.provider, doc, template=tpl, kb_id=self.kb_id, effort=effort, settings=self.s, out_error=r_errors)
                                        conn.commit()
                                        rendition_results.append({"template": tpl, "state": "made" if r_ok else "failed", "error": "" if r_ok else scrub_text(r_errors[0] if r_errors else "model error")})
                                    info["renditions"] = rendition_results
                                    if not regen_primary:
                                        made = [r for r in rendition_results if r["state"] == "made"]
                                        failed_r = [r for r in rendition_results if r["state"] == "failed"]
                                        if failed_r and not made:
                                            info["error"] = "정리본 재생성 실패 (" + (failed_r[0]["error"] or "model error") + ")"
                                        elif not made and not failed_r:
                                            info["error"] = "선택한 정리본이 이 문서에 없습니다 (정리본 추가로 만듭니다)"

                            if info.get("error"):
                                if not any(e.get("document_id") == did for e in errors):
                                    failed_count += 1
                                    errors.append({"document_id": did, "error": str(info["error"])})
                            else:
                                info["updated"] = True
                            targets_info.append(info)

                        if force and reset_graph:
                            bridges_restored = layer_bridges.restore_preserved_outbound_bridges(conn, self.kb_id, preserved_bridges)
                            inbound_bridges = layer_bridges.rebind_inbound_bridges_for_target_kb(conn, self.kb_id)
                            conn.commit()

                        if job is not None and hasattr(job, "update"):
                            # A target with an error is a failure: the job does not show "complete" for it.
                            failed = [t for t in targets_info if t.get("error")]
                            done_msg = "재적재 완료" if do_refetch else "재생성 완료"
                            if failed and len(failed) == len(targets_info):
                                job.update(
                                    stage="error",
                                    msg=("재적재 실패: " if do_refetch else "재생성 실패: ") + str(failed[0]["error"]),
                                    result={"count": len(targets_info), "targets": targets_info},
                                )
                            else:
                                job.update(
                                    stage="done",
                                    msg=f"{done_msg} (실패 {len(failed)}건)" if failed else done_msg,
                                    result={"count": len(targets_info), "targets": targets_info},
                                )
                        out_payload: dict[str, Any] = {
                            "dry_run": not force,
                            "graph_only": do_graph_only,
                            "reset_graph": bool(reset_graph),
                            "count": len(targets_info),
                            "targets": targets_info,
                            "failed_count": failed_count,
                            "errors": errors,
                            "provider": getattr(self.provider, "name", "unknown"),
                            "model": getattr(self.provider, "model", "unknown"),
                            "effort": provider_effort(self.provider, "default"),
                            "effective_source": getattr(getattr(self, "provider_context", None), "source", "admin"),
                        }
                        if reset_scope is not None:
                            out_payload["reset_scope"] = reset_scope
                        if force and reset_graph:
                            out_payload["checkpoint_path"] = checkpoint_path
                            out_payload["reset_counts"] = reset_counts
                            out_payload["bridges_restored"] = bridges_restored
                            out_payload["inbound_bridges"] = inbound_bridges
                        if audit_res is not None:
                            out_payload["model_counts"] = audit_res["model_counts"]
                            out_payload["total_documents"] = audit_res["total_documents"]
                            out_payload["mismatch_count"] = audit_res["mismatch_count"]
                        return out_payload
                    finally:
                        if old_effort is not None:
                            self.provider.effort = old_effort
                finally:
                    if force:
                        set_progress_callback(prev_cb)
        finally:
            conn.close()

    def backfill_minhashes(self, *, limit: int = 0) -> dict:
        """minhash 가 비어있는 기존 문서에 서명을 채운다 — **비파괴**(컬럼만 채움).

        근사 중복 게이트(dedup ③)가 기존 문서와도 비교하려면 모든 문서에 서명이 있어야 한다. 신규 적재는 자동 저장되지만 v6 이전 문서는 비어 있어 1회 백필이 필요하다. 그래프/추출/Gemini 호출 없음. 반환: {docs, filled}."""
        import json as _json

        from ..extract.document_merge import sync_document_minhash_and_bands
        from .normalize import minhash_signature

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            ids = dbm.documents_missing_minhash(conn, limit, kb_id=self.kb_id)
            out = {"docs": len(ids), "filled": 0}
            for did in ids:
                doc = dbm.get_document(conn, did, kb_id=self.kb_id)
                if doc is None:
                    continue
                sig = minhash_signature((doc.title or "") + " " + (doc.raw_text or ""))
                dbm.set_document_minhash(conn, did, _json.dumps(sig) if sig else None, kb_id=self.kb_id)
                if sig:
                    sync_document_minhash_and_bands(conn, did, kb_id=self.kb_id, minhash_json=_json.dumps(sig))
                    conn.commit()
                    out["filled"] += 1
            return out
        finally:
            conn.close()

    def scan_merge_candidates(self) -> dict[str, Any]:
        """Run deterministic candidate detection across this knowledge base (no model calls)."""
        from ..extract.document_merge import detect_candidates_for_kb

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            return detect_candidates_for_kb(conn, self.kb_id).to_dict()
        finally:
            conn.close()

    def recanonicalize_documents(self, *, apply: bool = True) -> dict:
        """기존 문서의 canonical_url 을 현재 규칙으로 재계산 — **비파괴**(URL 열만 갱신).

        canonicalize_url 규칙이 좋아지면(예: arxiv 버전 정규화) 이미 적재된 문서는 옛 canonical 을 그대로 들고 있어 같은 자료가 갈라진 채 남는다. 이 백필이 정렬한다. apply=False 면 변경 예정만 보고. 반환: {docs, changed, samples[...]}.
        """
        from .normalize import canonicalize_url

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            rows = conn.execute(
                "SELECT id, url, canonical_url FROM documents "
                "WHERE url IS NOT NULL").fetchall()
            out = {"docs": len(rows), "changed": 0, "samples": []}
            for r in rows:
                new = canonicalize_url(r["url"])
                if new and new != r["canonical_url"]:
                    out["changed"] += 1
                    if len(out["samples"]) < 20:
                        out["samples"].append(
                            {"id": r["id"], "from": r["canonical_url"], "to": new})
                    if apply:
                        conn.execute("UPDATE documents SET canonical_url=? WHERE id=?",
                                     (new, r["id"]))
            if apply:
                conn.commit()
            return out
        finally:
            conn.close()

    @_service_job(slot=False)
    def search(
        self,
        query: str,
        *,
        limit: int = 8,
        summarize: bool = True,
        mode: SearchMode = "hybrid",
        include_hidden: bool = True,
    ):
        from ..retrieval.query import search as _search

        if mode not in {"hybrid", "fts"}:
            raise ValueError(f"unsupported search mode: {mode}")
        if mode == "fts" and summarize:
            raise ValueError("fts search does not support summaries")

        conn = dbm.connect_existing(self.s.db_file, readonly=True)
        try:
            if mode == "fts":
                return _search(
                    conn,
                    None,
                    None,
                    query,
                    limit=limit,
                    summarize=summarize,
                    mode=mode,
                    include_hidden=include_hidden,
                    kb_id=self.kb_id,
                )
            vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
            return _search(
                conn,
                vstore,
                self.provider,
                query,
                limit=limit,
                summarize=summarize,
                mode=mode,
                include_hidden=include_hidden,
                kb_id=self.kb_id,
                embed_provider=getattr(self, "embed_provider", None),
            )
        finally:
            conn.close()

    @_service_job()
    def replay_failed(self, *, limit: int = 0, include_permanent: bool = False):
        """raw_inbox 의 status='error'(또는 include_permanent 시 'failed' 포함) 행을 원본 payload 로 재적재.

        재적재 요구의 실현: 알고리즘/quota 문제로 실패한 항목을 보관된 원본에서 재생. (payload 가 보관 파일 경로면 그 파일을, URL/text 면 그대로 다시 fetch) 반환: [(inbox_id, IngestReport), ...]
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        statuses = ("error", "failed") if include_permanent else ("error",)
        rows = dbm.inbox_by_statuses(conn, statuses, kb_id=self.kb_id)
        conn.close()
        if limit:
            rows = rows[:limit]
        out = []
        for row in rows:
            payload = row["file_ref"] or row["payload"]
            rep = self.ingest(
                payload, source="replay-failed",
                inbox_kind=row["kind"], file_name=row["file_name"],
                file_ref=row["file_ref"],
                extraction_mode=_inbox_extraction_mode(row),
            )
            out.append((row["id"], rep))
        return out

    @_service_job()
    def _retry_extract(self, document_id: str, inbox_id: int) -> IngestReport:
        """[자동복구] extract 단계에서 실패해 문서만 적재된 행을 재추출.

        re-fetch 없이(원본 raw_text 가 이미 DB 에 있음) extract→해소→관계만 다시 돌린다. dedup/nochange 가드를 모두 우회 = 429 등으로 추출만 막혔던 케이스의 진짜 복구. 성공하면 inbox 를 done 으로 갱신.
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        vstore = make_vector_store(conn, "brute", kb_id=self.kb_id)
        report = IngestReport(document_id=document_id)
        try:
            doc = dbm.get_document(conn, document_id, kb_id=self.kb_id)
            if doc is None:
                report.error = "document not found"
                return report
            report.source_type = doc.source_type
            report.partial = doc.partial
            report.title = doc.title
            try:
                ok, err = extract_resolve_store(
                    conn, self.provider, vstore, doc, report, kb_id=self.kb_id, settings=self.s, is_revision=True, inbox_id=inbox_id, classify_watch=False)
            except ProviderPolicyError as e:
                ok, err = False, error_text(e)
            if ok:
                dbm.mark_document_extraction_status(conn, document_id, "extracted", kb_id=self.kb_id, clear_claim=True)
                dbm.update_inbox(conn, inbox_id, status="done", document_id=document_id, kb_id=self.kb_id)
            else:
                report.error = err
            return report
        finally:
            conn.close()

    def _requeue_client_staged(self, document_id: str, inbox_id: int) -> IngestReport:
        """[자동복구] ``extraction_mode='client'`` 로 적재된 문서 행을 서버 LLM 없이 대기열로 복구."""
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        report = IngestReport(document_id=document_id)
        try:
            doc_row = dbm.get_document_row(conn, document_id, kb_id=self.kb_id)
            if doc_row is None:
                report.error = "document not found"
                return report
            report.source_type = doc_row["source_type"]
            report.title = doc_row["title"]
            if str(doc_row["extraction_status"] or "") == "extracted":
                dbm.update_inbox(conn, inbox_id, status="done", document_id=document_id, kb_id=self.kb_id)
                report.extraction_status = "extracted"
                return report
            dbm.mark_document_extraction_status(conn, document_id, "pending", kb_id=self.kb_id, clear_claim=True)
            dbm.update_inbox(conn, inbox_id, status="staged", document_id=document_id, kb_id=self.kb_id)
            report.staged = True
            report.extraction_status = "pending"
            report.message = STAGED_INGEST_MESSAGE
            return report
        finally:
            conn.close()

    def list_failures(self, *, limit: int = 10) -> list[dict]:
        """error/failed inbox 최신순 요약(텔레그램 /failed 용)."""
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            rows = dbm.inbox_failures(conn, limit=limit, kb_id=self.kb_id)
        finally:
            conn.close()
        return [
            {"id": r["id"], "status": r["status"], "kind": r["kind"],
             "attempts": r["attempts"], "document_id": r["document_id"],
             "payload": (r["file_ref"] or r["payload"] or "")[:120],
             "error": (r["error"] or "")[:200]}
            for r in rows
        ]

    @_service_job()
    def retry_inbox(self, inbox_id: int) -> IngestReport:
        """[수동 재시도] 텔레그램 /retry 등에서 특정 inbox 건 하나를 즉시 재적재.

        recover_failed 의 자동 게이팅(attempts 상한·백오프)을 무시하고 사용자가 명시적으로 요청한 1건만 처리한다. document_id 가 있으면(=extract 단계 실패) 재추출만, 없으면 fetch 부터 다시. 실패해도 영구실패로 굳히지 않고 status='error' 로 남겨 다음 자동/수동 재시도 기회를 유지한다(사용자가 직접 재시도했다는 사실만으로 상한을 확정짓지 않음).
        """
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        row = dbm.get_inbox(conn, inbox_id, kb_id=self.kb_id)
        conn.close()
        if row is None:
            rep = IngestReport()
            rep.error = f"inbox#{inbox_id} 없음"
            return rep

        if row["document_id"]:
            if _inbox_extraction_mode(row) == "client":
                rep = self._requeue_client_staged(row["document_id"], inbox_id)
            else:
                rep = self._retry_extract(row["document_id"], inbox_id)
        elif row["kind"] == "composite" and row["payload"] and row["file_ref"]:
            try:
                import json
                cdata = json.loads(row["payload"])
                curl = cdata.get("url")
                cname = row["file_name"] or cdata.get("attachment_name") or "attachment"
                ceffort = cdata.get("effort")
                cfull = bool(cdata.get("full_content", True))
                safe_file = _safe_raw_file_path(Path(self.s.data_dir), row["file_ref"])
                if curl and safe_file is not None:
                    rep = self.ingest_composite(
                        safe_file,
                        cname,
                        curl,
                        source="manual-retry",
                        inbox_id=inbox_id,
                        effort=ceffort,
                        full_content=cfull,
                        extraction_mode=_inbox_extraction_mode(row),
                    )
                else:
                    payload = row["file_ref"] or row["payload"]
                    rep = self.ingest(
                        payload, source="manual-retry", inbox_id=inbox_id,
                        inbox_kind=row["kind"], file_name=row["file_name"],
                        file_ref=row["file_ref"],
                        extraction_mode=_inbox_extraction_mode(row),
                    )
            except Exception:
                payload = row["file_ref"] or row["payload"]
                rep = self.ingest(
                    payload, source="manual-retry", inbox_id=inbox_id,
                    inbox_kind=row["kind"], file_name=row["file_name"],
                    file_ref=row["file_ref"],
                    extraction_mode=_inbox_extraction_mode(row),
                )
        else:
            payload = row["file_ref"] or row["payload"]
            rep = self.ingest(
                payload, source="manual-retry", inbox_id=inbox_id,
                inbox_kind=row["kind"], file_name=row["file_name"],
                file_ref=row["file_ref"],
                extraction_mode=_inbox_extraction_mode(row),
            )
        if rep.error:
            conn2 = dbm.connect(self.s.db_file)
            try:
                conn2.execute(
                    "UPDATE raw_inbox SET status='error', error=? WHERE id=?",
                    (_scrub_optional(rep.error), inbox_id))
                conn2.commit()
            finally:
                conn2.close()
        elif rep.document_id and not getattr(rep, "staged", False):
            from ..store import rendition_jobs as rj_store
            from .queue_manager import get_queue_coordinator
            from .renditions import _run_background_rendition_job

            queued_ids: list[int] = []
            conn2 = dbm.connect(self.s.db_file)
            try:
                queued_ids, _ = rj_store.promote_parent_jobs(
                    conn2, kb_id=self.kb_id, parent_inbox_id=inbox_id, document_id=str(rep.document_id)
                )
                for j in rj_store.list_jobs_by_parent(conn2, kb_id=self.kb_id, parent_inbox_id=inbox_id):
                    if j.status == "queued" and j.id not in queued_ids:
                        queued_ids.append(j.id)
                conn2.commit()
            finally:
                conn2.close()
            if queued_ids:
                coordinator = get_queue_coordinator(getattr(self.s, "data_dir", None))
                for jid in queued_ids:
                    coordinator.enqueue_rendition_job(
                        db_file=self.s.db_file,
                        kb_settings=self.s,
                        kb_id=self.kb_id,
                        job_id=jid,
                        run_fn=_run_background_rendition_job,
                    )
        return rep

    @_service_job()
    def recover_failed(
        self,
        *,
        max_attempts: int = 5,
        base_delay: float = 300.0,
        limit: int = 0,
        stale_received_sec: float | None = DEFAULT_STALE_RECEIVED_SEC,
        reporter: Any | None = None,
        on_progress: Callable[[str, str], None] | None = None,
    ) -> list[dict]:
        """[자동복구] error inbox 중 재시도 시각이 도래한 항목을 자동 재적재.

        replay_failed 가 *수동 전량* 재적재라면, 이쪽은 데몬(recover-loop)이 부르는 *게이팅된 자동* 경로:
          - 사전 정리: ``stale_received_sec`` 초 이상 ``status='received'`` 에 머물고 활성 작업(``get_active_jobs``)에 없는 행을 ``status='error'``, ``error='interrupted_by_restart'``, ``next_retry_at=NULL`` 로 전환.
          - 대상: status='error' AND attempts<max AND now>=next_retry_at (없으면 즉시).
          - 성공/duplicate: ingest 가 같은 inbox 행을 done/duplicate 로 갱신(멱등).
          - 실패: attempts+1, next_retry_at = now + base_delay·2^attempts(지수백오프).
            attempts 가 max 에 도달하면 status='failed'(영구실패)로 굳혀 무한재시도 차단. 반환: [{inbox_id, status, error?}, ...]
        """
        import time as _time

        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            if stale_received_sec is not None:
                active_payloads = _active_ingest_payloads(self.s.data_dir, kb_id=self.kb_id)
                requeued = dbm.requeue_stale_received_inbox(conn, stale_before=_time.time() - stale_received_sec, active_payloads=active_payloads, kb_id=self.kb_id)
                if requeued:
                    log.info("Requeued %d stale received raw_inbox row(s) for kb_id=%s: %s", len(requeued), self.kb_id, requeued)
            rows = dbm.due_for_recovery(conn, max_attempts=max_attempts, limit=limit, kb_id=self.kb_id)
        finally:
            conn.close()

        out: list[dict] = []
        for idx, row in enumerate(rows, 1):
            with _item_context(
                reporter,
                on_progress,
                idx,
                f"inbox#{row['id']}",
                title=f"수신 복구 ({row['document_id'] or row['kind']})",
                url=str(row['payload'] or ''),
            ) as step_cb:
                # 핵심 분기: extract 단계에서 실패한 행은 document 가 이미 적재돼 있어(=
                # document_id 보유) full re-ingest 하면 dedup 에 걸려 추출이 영영 안 된다.
                # 그 경우 기존 문서로 extract 만 재실행(dedup/nochange 우회)한다.
                # document_id 가 없으면 fetch 단계에서 실패한 것 → full re-ingest.
                if row["document_id"]:
                    if _inbox_extraction_mode(row) == "client":
                        step_cb("에이전트 대기열 상태로 복구 중...")
                        rep = self._requeue_client_staged(row["document_id"], row["id"])
                    else:
                        step_cb("기존 적재 문서 추출 재실행 중...")
                        rep = self._retry_extract(row["document_id"], row["id"])
                elif row["kind"] == "composite" and row["payload"] and row["file_ref"]:
                    try:
                        import json
                        cdata = json.loads(row["payload"])
                        curl = cdata.get("url")
                        cname = row["file_name"] or cdata.get("attachment_name") or "attachment"
                        ceffort = cdata.get("effort")
                        cfull = bool(cdata.get("full_content", True))
                        safe_file = _safe_raw_file_path(Path(self.s.data_dir), row["file_ref"])
                        if curl and safe_file is not None:
                            step_cb("복합 원문 재수집 및 파이프라인 재실행 중...")
                            rep = self.ingest_composite(
                                safe_file,
                                cname,
                                curl,
                                source="recover",
                                inbox_id=row["id"],
                                effort=ceffort,
                                full_content=cfull,
                                extraction_mode=_inbox_extraction_mode(row),
                            )
                        else:
                            payload = row["file_ref"] or row["payload"]
                            step_cb("원문 재수집 및 파이프라인 재실행 중...")
                            rep = self.ingest(
                                payload, source="recover", inbox_id=row["id"],
                                inbox_kind=row["kind"], file_name=row["file_name"],
                                file_ref=row["file_ref"],
                                extraction_mode=_inbox_extraction_mode(row),
                            )
                    except Exception:
                        payload = row["file_ref"] or row["payload"]
                        step_cb("원문 재수집 및 파이프라인 재실행 중...")
                        rep = self.ingest(
                            payload, source="recover", inbox_id=row["id"],
                            inbox_kind=row["kind"], file_name=row["file_name"],
                            file_ref=row["file_ref"],
                            extraction_mode=_inbox_extraction_mode(row),
                        )
                else:
                    payload = row["file_ref"] or row["payload"]
                    step_cb("원문 재수집 및 파이프라인 재실행 중...")
                    rep = self.ingest(
                        payload, source="recover", inbox_id=row["id"],
                        inbox_kind=row["kind"], file_name=row["file_name"],
                        file_ref=row["file_ref"],
                        extraction_mode=_inbox_extraction_mode(row),
                    )
                if rep.error is None:
                    # ingest 가 이미 done/duplicate 로 갱신함 → due 에 다시 안 잡힘.
                    out.append({"inbox_id": row["id"],
                                "status": "duplicate" if rep.duplicate else "done"})
                    continue
                attempts_now = (row["attempts"] or 0) + 1
                if attempts_now >= max_attempts:
                    final, nra = "failed", None
                else:
                    final = "error"
                    nra = _time.time() + base_delay * (2 ** (row["attempts"] or 0))
                conn2 = dbm.connect(self.s.db_file)
                try:
                    dbm.record_recovery_attempt(
                        conn2, row["id"], status=final,
                        document_id=rep.document_id, error=_scrub_optional(rep.error), next_retry_at=nra,
                        kb_id=self.kb_id)
                finally:
                    conn2.close()
                out.append({"inbox_id": row["id"], "status": final, "error": rep.error})
        return out

    def save_inbound_file(self, inbox_seq: int, src_path: Path, name: str) -> str:
        """텔레그램 등으로 받은 원본 파일을 raw/files 에 영구 보관."""
        from ..store.raw import save_raw_file

        return save_raw_file(self.s.data_dir, inbox_seq, src_path, name)

    def scan_truncation_status(self, doc_id: str | None = None) -> dict:
        """데이터베이스 내 문서들의 원문 절단 및 메타데이터 현황 스캔."""
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            return dbm.scan_truncation_status(conn, doc_id=doc_id, kb_id=self.kb_id)
        finally:
            conn.close()

    def backfill_truncation(
        self,
        *,
        doc_id: str | None = None,
        force: bool = False,
        mark_refresh: bool = False,
    ) -> dict:
        """메타데이터 누락 절단 문서에 raw_truncated 소급 갱신."""
        conn = dbm.connect(self.s.db_file)
        dbm.init_db(conn)
        try:
            return dbm.backfill_truncation_metadata(
                conn, doc_id=doc_id, force=force, mark_refresh=mark_refresh, kb_id=self.kb_id
            )
        finally:
            conn.close()


_ADMIN_ANY: tuple = ("admin-any",)


class IngestServicePool:
    """테마별 IngestService 인스턴스를 캐싱/풀링하여 다중 테마 적재를 라우팅.

    테마마다 소유 계정의 ``ProviderContext``를 정하고(설계 §10.2), 캐시 키에 컨텍스트(자격 ``credential_key``·출처 ``source``·등급)를
    넣는다. 관리자 테마는 지금처럼 프로바이더 하나(``shared_provider``)를 함께 쓰고, 멤버 테마는 계정 컨텍스트별 프로바이더를 쓴다.
    """

    def __init__(
        self,
        base_settings: Settings,
        base_service: IngestService | None = None,
        theme_manager: Any | None = None,
        account_id: int | None = None,
    ):
        self.base_settings = base_settings
        self.theme_manager = theme_manager or get_kb_manager(base_settings)
        self.base_service = base_service
        self._shared_provider: Any | None = base_service.provider if base_service else None
        self.account_id = account_id if account_id is not None else getattr(base_settings, "account_id", None)
        self._lock = threading.RLock()
        self._config_sig = _runtime_config_signature(getattr(base_settings, "data_dir", None))
        # kb_id -> (컨텍스트 캐시 키, 서비스)
        self._services: dict[int, tuple[tuple, IngestService]] = {}
        # kb_id -> (account of the context, ``_provider_context_state`` at the resolution that gave the service of ``_services``). While the state is the same, ``get_service`` gives that service and does not resolve the context again: a resolution decrypts the personal key and writes its record.
        self._context_states: dict[int, tuple[int | None, tuple]] = {}
        # 컨텍스트 캐시 키 -> 멤버 프로바이더(같은 계정·자격의 테마들이 함께 쓴다)
        self._member_providers: dict[tuple, Any] = {}
        self._member_embed_providers: dict[tuple, Any] = {}
        if base_service is not None:
            base_ctx = getattr(base_service, "provider_context", None)
            # 컨텍스트를 모르는(레거시·대역) 기본 서비스는 관리자 컨텍스트일 때만 재사용한다.
            base_key = (
                context_cache_key(base_ctx, getattr(base_service, "provider_error", None))
                if base_ctx is not None
                else _ADMIN_ANY
            )
            self._services[getattr(base_service, "kb_id", 0)] = (base_key, base_service)

    def _sync_runtime_config(self) -> None:
        """Reload ``providers.json`` and ``ingest_limits.json`` when their stat signature changes on disk."""
        with self._lock:
            data_dir = getattr(self.base_settings, "data_dir", None)
            if not data_dir or not hasattr(self.base_settings, "model_copy"):
                return
            sig = _runtime_config_signature(data_dir)
            if sig == self._config_sig:
                return
            updates: dict[str, Any] = {}
            try:
                base_path = Path(data_dir)
                if (base_path / "providers.json").is_file():
                    from ..core.provider_manager import ProviderManager

                    updates.update(ProviderManager(data_dir=base_path, auto_migrate=False).get_settings_dict())
                if (base_path / "ingest_limits.json").is_file():
                    from ..core.ingest_limit_manager import IngestLimitManager

                    updates.update(IngestLimitManager(data_dir=base_path, auto_migrate=False).get_settings_dict())
            except Exception as exc:  # noqa: BLE001 — keep previous settings if a transient file read fails
                log.warning("IngestServicePool failed to reload runtime config: %s", type(exc).__name__)
                return
            if updates:
                self.base_settings = self.base_settings.model_copy(update=updates)
            self._services.clear()
            self._context_states.clear()
            self._member_providers.clear()
            self._member_embed_providers.clear()
            self._shared_provider = None
            self.base_service = None
            self._config_sig = sig

    @property
    def shared_provider(self) -> Any:
        """관리자 컨텍스트 테마가 함께 쓰는 프로바이더(호환 속성). 멤버 테마에는 주입하지 않는다."""
        with self._lock:
            self._sync_runtime_config()
            if self._shared_provider is None:
                self._shared_provider = get_provider(self.base_settings)
            return self._shared_provider

    def get_service(
        self,
        theme_ref: int | str | None = None,
        account_id: int | None = None,
        *,
        acting_account_id: int | None = None,
    ) -> IngestService:
        """테마의 적재 서비스. 없는(삭제된) 테마면 ThemeNotFound를 그대로 올린다(캐시된 서비스도 쓰지 않는다).

        A shared knowledge base has no owner: work that a person starts in it runs with the provider context of that person (``acting_account_id``; design Section 13.1 rule 5). Without it (server jobs), the server context applies.
        """
        with self._lock:
            self._sync_runtime_config()
            eff_account_id = account_id if account_id is not None else self.account_id
            if theme_ref is None or str(theme_ref).strip() == "":
                if eff_account_id is not None:
                    theme = self.theme_manager.personal_kb_for(eff_account_id)
                else:
                    theme = self.theme_manager.get_kb(None)
            else:
                theme = self.theme_manager.get_kb(theme_ref)

            owner_id = getattr(theme, "account_id", eff_account_id)
            if owner_id is None and getattr(theme, "is_shared", False):
                owner_id = acting_account_id
            theme_settings = self.theme_manager.get_settings_for_kb(theme.id, self.base_settings)
            cached = self._services.get(theme.id)
            state = _provider_context_state(theme_settings, owner_id)
            if state is not None and cached is not None and self._context_states.get(theme.id) == (owner_id, state):
                return cached[1]
            self._context_states.pop(theme.id, None)
            ctx, error = resolve_service_context(theme_settings, owner_id)
            key = context_cache_key(ctx, error)
            if cached is not None and (cached[0] == key or (cached[0] == _ADMIN_ANY and ctx.is_admin)):
                if state is not None:
                    self._context_states[theme.id] = (owner_id, state)
                return cached[1]
            if ctx.is_admin:
                provider = self.shared_provider
                embed_provider = self.shared_provider
            elif error is not None:
                provider = None  # 서비스가 정책 오류를 내는 자리표시자를 만든다
                embed_provider = None
            else:
                provider = self._member_providers.get(key)
                embed_provider = self._member_embed_providers.get(key)
            svc = IngestService(
                theme_settings,
                provider=provider,
                embed_provider=embed_provider,
                kb_id=theme.id,
                account_id=owner_id,
                provider_context=ctx,
                provider_error=error,
            )
            if error is None and not ctx.is_admin:
                self._member_providers[key] = svc.provider
                self._member_embed_providers[key] = svc.embed_provider
            self._services[theme.id] = (key, svc)
            if state is not None:
                self._context_states[theme.id] = (owner_id, state)
            return svc

    def remove_service(self, kb_id: int) -> None:
        """테마 삭제 시 캐싱된 IngestService 인스턴스 정리."""
        with self._lock:
            self._services.pop(kb_id, None)
            self._context_states.pop(kb_id, None)

    def clear(self, base_settings: Settings | None = None) -> None:
        """캐시된 서비스와 프로바이더를 모두 버린다(프로바이더 설정·서버 등급·키 변경 뒤). 다음 ``get_service``가 새로 만든다.

        ``base_settings``를 넘기면 이후 서비스는 그 설정에서 만든다(관리자 공유 프로바이더 포함).
        """
        with self._lock:
            if base_settings is not None:
                self.base_settings = base_settings
            self._services.clear()
            self._context_states.clear()
            self._member_providers.clear()
            self._member_embed_providers.clear()
            self._shared_provider = None
            self.base_service = None
            self._config_sig = _runtime_config_signature(getattr(self.base_settings, "data_dir", None))
