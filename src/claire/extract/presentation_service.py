"""Presentation management service.

Handles LLM-driven presentation authoring (composition), AOT caching,
cache invalidation, and orchestration with the Asciidoctor reveal.js compiler.
"""

import asyncio
import hashlib
import logging
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..core.ports import get_slide_renderer
from .prompts import PRESENTATION_PROMPT_VERSION
from ..ontology.base import Document, is_document_id
from ..store import db as dbm

log = logging.getLogger(__name__)

# Concurrency slot = 1: Dedicated worker pool and semaphore to prevent freezing the server
_PRES_SEMAPHORE = asyncio.Semaphore(1)
_PRES_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pres-worker")
_PRES_IN_FLIGHT: dict[str, asyncio.Future[dict]] = {}
_PRES_IN_FLIGHT_LOCK = asyncio.Lock()

PRESENTATIONS_DIRNAME = "presentations"


def presentation_kb_dir(data_dir: Path | str, kb_id: int) -> Path:
    """The folder of the presentation files of one knowledge base: ``<data_dir>/presentations/<kb_id>``."""
    return Path(data_dir) / PRESENTATIONS_DIRNAME / str(int(kb_id))


def presentation_file(data_dir: Path | str, kb_id: int, doc_id: str, suffix: str) -> Path:
    """The file ``<doc_id><suffix>`` of a presentation. ``doc_id`` must have the form of a document ID, so the path stays in the folder of the knowledge base."""
    if not is_document_id(doc_id):
        raise ValueError(f"invalid document id: {doc_id!r}")
    if suffix not in (".html", ".adoc"):
        raise ValueError(f"invalid presentation file suffix: {suffix!r}")
    return presentation_kb_dir(data_dir, kb_id) / f"{doc_id}{suffix}"


def relocate_flat_presentation_files(data_dir: Path | str, db_file: Path | str) -> dict[str, int]:
    """Move the presentation files of the old flat layout (``presentations/<doc_id>.html|.adoc``) to the folder of the knowledge base of their document.

    The server calls this at the start. The ``documents`` row of a file gives its knowledge base, and ``document_presentations.file_path`` gets the new path. A file whose name is not a document ID, whose document is not in the database, or whose new path is already in use stays where it is, with a log entry. An error does not stop the start of the server.
    """
    stats = {"moved": 0, "kept": 0}
    flat_dir = Path(data_dir) / PRESENTATIONS_DIRNAME
    try:
        if not flat_dir.is_dir():
            return stats
        files = sorted(p for p in flat_dir.iterdir() if p.is_file() and p.suffix in (".html", ".adoc"))
    except OSError as exc:
        log.warning("presentation files: cannot read %s: %s", flat_dir, type(exc).__name__)
        return stats
    if not files:
        return stats
    try:
        conn = dbm.connect_existing(db_file)
    except Exception as exc:  # noqa: BLE001 - the start of the server continues without the move
        log.warning("presentation files: %d file(s) of the old layout stay in %s, the database is not available: %s", len(files), flat_dir, type(exc).__name__)
        stats["kept"] = len(files)
        return stats
    try:
        for path in files:
            doc_id = path.stem
            try:
                row = conn.execute("SELECT kb_id FROM documents WHERE id=?", (doc_id,)).fetchone() if is_document_id(doc_id) else None
                if row is None:
                    log.warning("presentation files: %s stays in the old layout, no document of this server has its ID", path.name)
                    stats["kept"] += 1
                    continue
                kb_id = int(row[0])
                target = presentation_file(data_dir, kb_id, doc_id, path.suffix)
                if target.exists():
                    log.warning("presentation files: %s stays in the old layout, %s exists already", path.name, target)
                    stats["kept"] += 1
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, target)
                if path.suffix == ".html":
                    conn.execute("UPDATE document_presentations SET file_path=? WHERE document_id=? AND kb_id=?", (str(target), doc_id, kb_id))
                    conn.commit()
                stats["moved"] += 1
            except (OSError, sqlite3.Error, ValueError) as exc:
                log.warning("presentation files: %s stays in the old layout: %s", path.name, type(exc).__name__)
                stats["kept"] += 1
    finally:
        conn.close()
    if stats["moved"]:
        log.info("presentation files: %d file(s) moved to the folders of their knowledge bases", stats["moved"])
    return stats


class PresentationService:
    def __init__(
        self,
        data_dir: Path | str | None = None,
        settings: Any = None,
        kb_id: int | None = None,
    ) -> None:
        self.settings = settings
        # 테마별 Settings 사본은 kb_id를 가진다(KnowledgeBaseManager._settings_for_theme_info). 요청 경로는 명시해서 넘긴다.
        self.kb_id = kb_id if kb_id is not None else getattr(settings, "kb_id", 0)
        if data_dir is None:
            self.data_dir = Path(settings.data_dir if settings else "data")
        else:
            self.data_dir = Path(data_dir)
        self.presentations_dir = presentation_kb_dir(self.data_dir, self.kb_id)
        self.presentations_dir.mkdir(parents=True, exist_ok=True)

    def _base_settings(self) -> Any:
        if self.settings is not None:
            return self.settings
        from ..core.config import get_settings  # 설정 없이 만든 서비스 = 호스트 운영자(CLI) 경로

        return get_settings()

    def _theme_owner(self, conn: sqlite3.Connection | None) -> int | None:
        """테마 소유 계정. 테마 행이 없으면(레거시 단일 테마) None = 호스트 운영자."""
        explicit = getattr(self.settings, "account_id", None) if self.settings is not None else None
        if conn is not None:
            try:
                row = conn.execute("SELECT account_id FROM knowledge_bases WHERE id=?", (self.kb_id,)).fetchone()
            except sqlite3.Error:
                row = None
            if row is not None and row[0] is not None:
                return int(row[0])
        return int(explicit) if explicit is not None else None

    def provider_context(self, conn: sqlite3.Connection | None = None) -> Any:
        """테마 소유 계정의 ``ProviderContext``. 정할 수 없으면 그 정책 예외를 낸다(fail-closed)."""
        from ..accounts.provider_policy import context_of, resolve_provider_context

        base = self._base_settings()
        attached = context_of(base)
        if attached is not None and not attached.is_admin:
            # 호출자가 이미 테마 소유 계정의 컨텍스트를 입힌 설정을 넘겼다(서버 경로).
            return attached
        return resolve_provider_context(self._theme_owner(conn), settings=base)

    def _provider_for_context(self, ctx: Any) -> Any:
        """컨텍스트 사본으로 프로바이더를 만든다. 멤버는 ``presentation`` 기능 게이트와 원장 훅을 거친다."""
        from ..accounts.provider_policy import require_feature, settings_for_context
        from .provider import get_provider

        base = self._base_settings()
        if ctx.is_admin:
            return get_provider(base)
        require_feature(ctx, "presentation")
        provider = get_provider(settings_for_context(base, ctx))
        if hasattr(provider, "usage_hooks"):
            from ..accounts import server_tier
            from ..store import auth_db

            provider.usage_hooks = server_tier.usage_hooks_for(
                ctx, auth_db_path=auth_db.auth_db_path(base.data_dir)
            )
        return provider

    @classmethod
    def is_engine_available(cls) -> bool:
        """Check if asciidoctor-revealjs compiler is available on system."""
        return get_slide_renderer().find_asciidoctor_executable() is not None

    @classmethod
    def is_in_flight(cls, key: str) -> bool:
        """Check if a presentation authoring/compiling job is currently in-flight."""
        return key in _PRES_IN_FLIGHT

    def get_presentation_file_path(self, doc_id: str) -> Path:
        """Get output path for compiled presentation HTML file. ``ValueError`` when ``doc_id`` is not a document ID."""
        return presentation_file(self.data_dir, self.kb_id, doc_id, ".html")

    def get_presentation_adoc_path(self, doc_id: str) -> Path:
        """Get output path for authored presentation AsciiDoc source file. ``ValueError`` when ``doc_id`` is not a document ID."""
        return presentation_file(self.data_dir, self.kb_id, doc_id, ".adoc")

    def _in_flight_key(self, doc_id: str, theme: str, transition: str) -> str:
        """The key of a running job. It has the knowledge base, because each knowledge base has its own files."""
        return f"{self.kb_id}:{doc_id}:{theme}:{transition}"

    def get_presentation_metadata(
        self, conn: sqlite3.Connection, doc_id: str
    ) -> dict | None:
        """Get presentation record from database if exists."""
        meta = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id)
        if meta:
            has_valid_authoring = bool(
                meta.get("authoring_provider")
                and meta.get("presentation_adoc")
                and meta.get("prompt_version") == PRESENTATION_PROMPT_VERSION
            )
            meta["is_ready"] = bool(meta.get("status") == "ready" and has_valid_authoring)
            if not has_valid_authoring and meta.get("status") == "ready":
                meta["status"] = "stale"
        return meta

    async def compose_presentation(
        self,
        conn: sqlite3.Connection,
        doc_id: str,
        *,
        provider: Any = None,
        focus: str | None = None,
        slide_budget: int = 10,
        theme: str = "night",
        transition: str = "slide",
        effort: str | None = None,
    ) -> dict:
        """원문 기술 지식을 바탕으로 LLM을 호출하여 발표 전용 AsciiDoc 덱과 발표자 노트를 집필한다.

        The document must be in the knowledge base of the service (``KeyError`` otherwise), and the theme and the transition must be known values (``ValueError``). Both checks come before the LLM call.
        """
        get_slide_renderer().validate_presentation_style(theme, transition)
        html_file = self.get_presentation_file_path(doc_id)
        row = conn.execute(
            """
            SELECT id, title, author, published_at, detail, detail_format, meta, url, canonical_url, raw_text
            FROM documents
            WHERE id = ? AND kb_id = ?
            """,
            (doc_id, self.kb_id),
        ).fetchone()

        if not row:
            raise KeyError(f"Document not found: {doc_id}")

        detail = (row["detail"] or row["raw_text"] or "").strip()
        if not detail:
            raise ValueError(f"Document {doc_id} has no detail or raw content to present")

        summary = dbm.latest_extraction_summary(conn, doc_id, kb_id=self.kb_id)

        # Provider resolving: 테마 소유 계정의 컨텍스트(설계 §10.2). 멤버는 presentation 기능이 켜져 있어야 한다.
        ctx = self.provider_context(conn)
        if provider is None:
            provider = self._provider_for_context(ctx)
        else:
            from ..accounts.provider_policy import require_feature

            require_feature(ctx, "presentation")
        if effort:
            from ..accounts.provider_policy import clamp_effort

            effort = clamp_effort(ctx, effort)

        import json
        meta_dict = {}
        if "meta" in row.keys() and row["meta"]:
            try:
                meta_dict = json.loads(row["meta"])
            except Exception:
                meta_dict = {}

        # Create Document object for provider call
        doc_obj = Document(
            id=doc_id,
            title=row["title"] or "Claire Bible Document",
            url=row["url"] or row["canonical_url"] or "",
            author=row["author"],
            published_at=row["published_at"],
            raw_text=detail,
            meta=meta_dict,
        )

        # Hash calculations
        content_hash = hashlib.sha256(detail.encode("utf-8")).hexdigest()

        # Mark composing state in DB so clients know work is in progress
        dbm.save_document_presentation(
            conn,
            document_id=doc_id,
            kb_id=self.kb_id,
            content_hash=content_hash,
            adoc_hash="",
            cache_key="",
            file_path=str(html_file),
            file_size=0,
            theme=theme,
            transition=transition,
            slide_count=0,
            presentation_adoc="",
            status="composing",
        )

        t_start = time.perf_counter()
        try:
            loop = asyncio.get_running_loop()
            deck_adoc = await loop.run_in_executor(
                _PRES_EXECUTOR,
                lambda: provider.compose_presentation(
                    doc_obj,
                    summary=summary,
                    focus=focus,
                    slide_budget=slide_budget,
                    theme=theme,
                    transition=transition,
                    effort=effort,
                ),
            )
        except Exception as exc:
            from ..core.secret_scrub import scrub_exception

            dbm.update_document_presentation_status(
                conn,
                document_id=doc_id,
                kb_id=self.kb_id,
                status="failed",
                error_message=scrub_exception(exc),
            )
            raise
        compose_ms = int((time.perf_counter() - t_start) * 1000)
        adoc_hash = hashlib.sha256(deck_adoc.encode("utf-8")).hexdigest()
        cache_key = hashlib.sha256(
            f"{adoc_hash}:{theme}:{transition}".encode("utf-8")
        ).hexdigest()

        # Count slides
        slide_count = deck_adoc.count("\n== ") + deck_adoc.count("\n=== ") + 1

        # Save .adoc to disk
        adoc_file = self.get_presentation_adoc_path(doc_id)
        adoc_file.parent.mkdir(parents=True, exist_ok=True)
        adoc_file.write_text(deck_adoc, encoding="utf-8")

        # Save to DB
        provider_name = getattr(provider, "name", "unknown")
        provider_model = getattr(provider, "model", "")
        dbm.save_presentation_adoc(
            conn,
            document_id=doc_id,
            kb_id=self.kb_id,
            presentation_adoc=deck_adoc,
            content_hash=content_hash,
            adoc_hash=adoc_hash,
            authoring_provider=provider_name,
            authoring_model=provider_model,
            prompt_version=PRESENTATION_PROMPT_VERSION,
            compose_duration_ms=compose_ms,
            slide_count=slide_count,
            theme=theme,
            transition=transition,
            cache_key=cache_key,
            file_path=str(html_file),
            status="authored",
        )

        record = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id)
        return record or {}

    async def compile_presentation(
        self,
        conn: sqlite3.Connection,
        doc_id: str,
        *,
        presentation_adoc: str | None = None,
        theme: str = "night",
        transition: str = "slide",
        force_recompile: bool = False,
    ) -> dict:
        """저작된 AsciiDoc 프레젠테이션 덱을 asciidoctor-revealjs로 즉시 컴파일한다. ``ValueError`` before any work when the theme or the transition is not a known value."""
        get_slide_renderer().validate_presentation_style(theme, transition)
        target_file = self.get_presentation_file_path(doc_id)
        existing = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id)

        # 1. Resolve presentation AsciiDoc source
        adoc_content = presentation_adoc
        if not adoc_content:
            adoc_content = dbm.get_presentation_adoc(conn, doc_id, kb_id=self.kb_id)
        if not adoc_content:
            adoc_path = self.get_presentation_adoc_path(doc_id)
            if adoc_path.exists():
                adoc_content = adoc_path.read_text(encoding="utf-8")

        # Strict validation: Authored presentation is required; fallback is removed.
        if not adoc_content:
            err_msg = (
                f"Document {doc_id} has no authored presentation source. "
                "LLM composition is strictly required before compiling."
            )
            if existing:
                dbm.update_document_presentation_status(
                    conn,
                    document_id=doc_id,
                    kb_id=self.kb_id,
                    status="failed",
                    error_message="저작된 프레젠테이션 소스가 없습니다. LLM 생성을 먼저 실행해야 합니다.",
                )
            else:
                dbm.save_document_presentation(
                    conn,
                    document_id=doc_id,
                    kb_id=self.kb_id,
                    content_hash="",
                    cache_key="",
                    file_path=str(target_file),
                    file_size=0,
                    status="failed",
                    error_message="저작된 프레젠테이션 소스가 없습니다. LLM 생성을 먼저 실행해야 합니다.",
                )
            raise ValueError(err_msg)

        # 2. Check cache
        content_hash = (existing or {}).get("content_hash") or hashlib.sha256(adoc_content.encode("utf-8")).hexdigest()
        adoc_hash = hashlib.sha256(adoc_content.encode("utf-8")).hexdigest()
        cache_key = hashlib.sha256(f"{adoc_hash}:{theme}:{transition}".encode("utf-8")).hexdigest()

        has_valid_authoring = bool(
            existing
            and existing.get("authoring_provider")
            and existing.get("presentation_adoc")
            and existing.get("prompt_version") == PRESENTATION_PROMPT_VERSION
        )

        if (
            not force_recompile
            and existing
            and has_valid_authoring
            and existing.get("status") == "ready"
            and (existing.get("adoc_hash") == adoc_hash or existing.get("cache_key") == cache_key)
            and existing.get("theme") == theme
            and existing.get("transition") == transition
            and target_file.exists()
        ):
            res_dict = dict(existing)
            res_dict["is_ready"] = True
            return res_dict

        # 3. Prepare compiler attributes (theme, customcss, revealjsdir)
        slide_renderer = get_slide_renderer()
        compiler_adoc = slide_renderer.prepare_presentation_adoc_for_compile(
            adoc_content,
            theme=theme,
            transition=transition,
            customcss="/static/css/reveal-claire.css",
            revealjsdir="/static/vendor/reveal.js",
        )

        slide_count = compiler_adoc.count("\n== ") + compiler_adoc.count("\n=== ") + 1

        # Mark compiling
        dbm.save_document_presentation(
            conn,
            document_id=doc_id,
            kb_id=self.kb_id,
            content_hash=content_hash,
            adoc_hash=adoc_hash,
            cache_key=cache_key,
            file_path=str(target_file),
            file_size=0,
            theme=theme,
            transition=transition,
            slide_count=slide_count,
            presentation_adoc=adoc_content,
            status="compiling",
        )

        # 4. Execute compilation
        try:
            # The deduplication key of the compiler has the knowledge base: two knowledge bases do not share a compilation.
            _, duration_ms = await slide_renderer.compile_presentation_html(
                compiler_adoc,
                target_file,
                doc_id=f"{self.kb_id}:{doc_id}",
                theme=theme,
                transition=transition,
            )
            file_size = target_file.stat().st_size

            auth_prov = (existing or {}).get("authoring_provider")
            auth_model = (existing or {}).get("authoring_model")
            comp_dur = (existing or {}).get("compose_duration_ms", 0)

            dbm.save_document_presentation(
                conn,
                document_id=doc_id,
                kb_id=self.kb_id,
                content_hash=content_hash,
                adoc_hash=adoc_hash,
                cache_key=cache_key,
                file_path=str(target_file),
                file_size=file_size,
                theme=theme,
                transition=transition,
                slide_count=slide_count,
                presentation_adoc=adoc_content,
                authoring_provider=auth_prov,
                authoring_model=auth_model,
                prompt_version=PRESENTATION_PROMPT_VERSION,
                compose_duration_ms=comp_dur,
                status="ready",
                error_message=None,
                compile_duration_ms=duration_ms,
            )
        except Exception as exc:
            from ..core.secret_scrub import scrub_exception

            dbm.update_document_presentation_status(
                conn,
                document_id=doc_id,
                kb_id=self.kb_id,
                status="failed",
                error_message=scrub_exception(exc),
            )
            raise

        record = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id) or {}
        if record.get("status") == "ready":
            record["is_ready"] = True
        return record

    async def get_or_create_presentation(
        self,
        conn: sqlite3.Connection,
        doc_id: str,
        *,
        force_compose: bool = False,
        force_recompile: bool = False,
        provider: Any = None,
        focus: str | None = None,
        slide_budget: int = 10,
        theme: str = "night",
        transition: str = "slide",
        effort: str | None = None,
        allow_compose: bool = True,
    ) -> dict:
        """저작 및 컴파일을 오케스트레이션하여 유효한 프레젠테이션을 보장한다. The document must be in the knowledge base of the service (``KeyError`` otherwise)."""
        get_slide_renderer().validate_presentation_style(theme, transition)
        target_file = self.get_presentation_file_path(doc_id)
        existing = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id)

        # Check document detail or raw_text
        row = conn.execute("SELECT detail, raw_text FROM documents WHERE id = ? AND kb_id = ?", (doc_id, self.kb_id)).fetchone()
        if not row:
            raise KeyError(f"Document not found: {doc_id}")
        content = (row["detail"] or row["raw_text"] or "").strip()
        if not content:
            raise ValueError(f"Document {doc_id} has no detail or raw content to present")

        current_content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

        has_valid_authoring = bool(
            existing
            and existing.get("authoring_provider")
            and existing.get("presentation_adoc")
            and existing.get("prompt_version") == PRESENTATION_PROMPT_VERSION
        )

        # If cache is valid and up to date, return directly
        if (
            not force_compose
            and not force_recompile
            and has_valid_authoring
            and existing.get("status") == "ready"
            and existing.get("content_hash") == current_content_hash
            and existing.get("theme") == theme
            and existing.get("transition") == transition
            and target_file.exists()
        ):
            return existing

        has_adoc = bool(existing and existing.get("presentation_adoc") and has_valid_authoring)

        cache_key_inflight = self._in_flight_key(doc_id, theme, transition)

        # If composition is disallowed (e.g. from read-only GET routes)
        if not allow_compose:
            if (
                not force_recompile
                and existing
                and has_valid_authoring
                and existing.get("status") == "ready"
                and target_file.exists()
            ):
                return existing
            if cache_key_inflight in _PRES_IN_FLIGHT:
                async with _PRES_IN_FLIGHT_LOCK:
                    if cache_key_inflight in _PRES_IN_FLIGHT:
                        return await _PRES_IN_FLIGHT[cache_key_inflight]
            return {
                "document_id": doc_id,
                "status": (existing.get("status") if existing and has_valid_authoring else "not_created"),
                "file_path": str(target_file),
                "is_ready": False,
                "error_message": (existing.get("error_message") if existing else None),
            }

        async with _PRES_IN_FLIGHT_LOCK:
            if cache_key_inflight in _PRES_IN_FLIGHT:
                future = _PRES_IN_FLIGHT[cache_key_inflight]
                return await future
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            _PRES_IN_FLIGHT[cache_key_inflight] = future

        try:
            async with _PRES_SEMAPHORE:
                existing = dbm.get_document_presentation(conn, doc_id, kb_id=self.kb_id)
                has_valid_authoring = bool(
                    existing
                    and existing.get("authoring_provider")
                    and existing.get("presentation_adoc")
                    and existing.get("prompt_version") == PRESENTATION_PROMPT_VERSION
                )
                has_adoc = bool(existing and existing.get("presentation_adoc") and has_valid_authoring)

                if force_compose or not has_adoc:
                    await self.compose_presentation(
                        conn,
                        doc_id,
                        provider=provider,
                        focus=focus,
                        slide_budget=slide_budget,
                        theme=theme,
                        transition=transition,
                        effort=effort,
                    )

                res = await self.compile_presentation(
                    conn,
                    doc_id,
                    theme=theme,
                    transition=transition,
                    force_recompile=force_recompile,
                )
                if not future.done():
                    future.set_result(res)
                return res
        except Exception as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        finally:
            async with _PRES_IN_FLIGHT_LOCK:
                _PRES_IN_FLIGHT.pop(cache_key_inflight, None)
