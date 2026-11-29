"""Additional renditions of an ingest request (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rule 1).

Each ingest makes the 대표 정리본 (template ``standard``). The request selects the other templates with the required field ``renditions`` (a list, which can be empty: no hidden default). The web routes and API v1 use this module.
"""

from __future__ import annotations

from typing import Any

from ..extract.rendition_templates import ADDITIONAL_RENDITION_TEMPLATES
from ..store import db as dbm
from ..store import document_renditions as renditions_store
from ..store import rendition_jobs as rj_store
from . import client_extraction as ce

__all__ = ["enqueue_ingest_renditions", "parse_rendition_selection", "run_ingest_renditions"]


def parse_rendition_selection(raw: Any) -> list[str]:
    """The field ``renditions`` of an ingest request: a list of distinct values of ``concise`` and ``academic``. ``ValueError`` for a missing field or another value."""
    if not isinstance(raw, list) or any(not isinstance(t, str) or t not in ADDITIONAL_RENDITION_TEMPLATES for t in raw) or len(set(raw)) != len(raw):
        raise ValueError(f"renditions must be a list of distinct values of {list(ADDITIONAL_RENDITION_TEMPLATES)}")
    return list(raw)


def _run_background_rendition_job(kb_settings: Any, kb_id: int, job_id: int) -> None:
    from .service import IngestService

    IngestService(kb_settings, kb_id=kb_id).run_rendition_job(job_id)


def enqueue_ingest_renditions(
    *,
    kb_settings: Any,
    db_file: Any,
    kb_id: int,
    report: Any,
    templates: list[str],
    extraction_mode: str,
    effort: str | None,
    source: str = "web",
) -> list[dict[str, Any]]:
    """Enqueue additional renditions after the primary ingest completes and return immediate queue state items."""
    if not templates:
        return []
    doc_id = getattr(report, "document_id", None)
    if not doc_id or getattr(report, "error", None):
        return [{"template": t, "state": "failed", "error": "no_document"} for t in templates]
    if extraction_mode == "client":
        conn = dbm.connect_existing(db_file)
        try:
            ce.request_client_renditions(conn, kb_id=kb_id, document_id=doc_id, templates=templates)
            conn.commit()
        except ce.ClientExtractionError as exc:
            return [{"template": t, "state": "failed", "error": exc.code} for t in templates]
        finally:
            conn.close()
        return [{"template": t, "state": "queued", "error": ""} for t in templates]

    from .queue_manager import get_queue_coordinator

    inbox_id = getattr(report, "inbox_id", None)
    data_dir = getattr(kb_settings, "data_dir", None)
    coordinator = get_queue_coordinator(data_dir)
    out: list[dict[str, Any]] = []
    to_enqueue: list[int] = []

    def _prepare() -> None:
        conn = dbm.connect_existing(db_file)
        try:
            present = {r.template for r in renditions_store.list_renditions(conn, str(doc_id), int(kb_id))}
            by_tpl: dict[str, rj_store.RenditionJob] = {}
            if inbox_id is not None:
                for job in rj_store.list_jobs_by_parent(conn, kb_id=int(kb_id), parent_inbox_id=int(inbox_id)):
                    if job.status != "cancelled":
                        by_tpl[job.template] = job
            changed = False
            for tpl in templates:
                if tpl in present:
                    out.append({"template": tpl, "state": "existing", "error": ""})
                    continue
                existing_job = by_tpl.get(tpl)
                if existing_job is not None and existing_job.status == "waiting_parent" and inbox_id is not None:
                    rj_store.promote_parent_jobs(conn, kb_id=int(kb_id), parent_inbox_id=int(inbox_id), document_id=str(doc_id))
                    changed = True
                    existing_job = rj_store.get_job(conn, existing_job.id)
                if existing_job is not None and existing_job.status in ("queued", "running"):
                    jid = existing_job.id
                elif existing_job is not None and existing_job.status == "done":
                    out.append({"template": tpl, "state": "existing", "error": ""})
                    continue
                else:
                    jid, _ = rj_store.create_or_get_queued_job(
                        conn,
                        kb_id=int(kb_id),
                        document_id=str(doc_id),
                        template=tpl,
                        effort=effort,
                        source=source,
                        parent_inbox_id=int(inbox_id) if inbox_id is not None else None,
                    )
                    changed = True
                to_enqueue.append(jid)
                out.append({"template": tpl, "state": "queued", "error": "", "job_id": jid})
            if changed:
                conn.commit()
        finally:
            conn.close()

    coordinator.run_serialized_write(_prepare, operation="enqueue_ingest_renditions")
    for jid in to_enqueue:
        coordinator.enqueue_rendition_job(
            db_file=db_file,
            kb_settings=kb_settings,
            kb_id=int(kb_id),
            job_id=jid,
            run_fn=_run_background_rendition_job,
        )
    return out


def run_ingest_renditions(
    *,
    kb_svc: Any,
    db_file: Any,
    kb_id: int,
    report: Any,
    templates: list[str],
    extraction_mode: str,
    effort: str | None,
) -> list[dict[str, str]]:
    """The additional renditions after the ingest made the document and its 대표 정리본: one item ``{"template", "state", "error"}`` for each template.

    With the server API (``provider``) they run synchronously (reusing any pre-created ``rendition_jobs`` rows when present so failures persist). With an agent client (``client``) they go into the staged task (state ``queued``), and the client writes them with the extraction. An ingest without a document gives ``failed`` with ``no_document``.
    """
    if not templates:
        return []
    doc_id = getattr(report, "document_id", None)
    if not doc_id or getattr(report, "error", None):
        return [{"template": t, "state": "failed", "error": "no_document"} for t in templates]
    if extraction_mode == "client":
        conn = dbm.connect_existing(db_file)
        try:
            ce.request_client_renditions(conn, kb_id=kb_id, document_id=doc_id, templates=templates)
            conn.commit()
        except ce.ClientExtractionError as exc:
            return [{"template": t, "state": "failed", "error": exc.code} for t in templates]
        finally:
            conn.close()
        return [{"template": t, "state": "queued", "error": ""} for t in templates]

    inbox_id = getattr(report, "inbox_id", None)
    if inbox_id is not None and hasattr(kb_svc, "run_rendition_job"):
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            jobs = [j for j in rj_store.list_jobs_by_parent(conn, kb_id=int(kb_id), parent_inbox_id=int(inbox_id)) if j.status != "cancelled"]
        finally:
            conn.close()
        by_tpl = {j.template: j for j in jobs}
        if all(t in by_tpl for t in templates):
            out: list[dict[str, str]] = []
            for tpl in templates:
                job = by_tpl[tpl]
                if job.status == "done":
                    out.append({"template": tpl, "state": "existing", "error": ""})
                    continue
                res = kb_svc.run_rendition_job(job.id)
                out.append({"template": tpl, "state": str(res.get("state") or "failed"), "error": str(res.get("error") or "")})
            return out
    return kb_svc.add_renditions(doc_id, templates, effort=effort)
