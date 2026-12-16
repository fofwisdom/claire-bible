"""Outbound FEP-22cd translation assembly from locally stored translations (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU6).

This module ONLY reads ``stored_translations`` whose ``source_hash`` matches the live object text. It NEVER invokes any external translation provider.
"""

from __future__ import annotations

import html as _html
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Final

from ..extract.rendition_templates import PRIMARY_RENDITION_TEMPLATE
from ..federation import portable
from ..store import accounts as accounts_store
from ..store import federation as federation_store
from ..store import federation_notes as notes_store
from ..store import permalinks
from ..store import translations as translations_store
from . import service, sources

__all__ = [
    "MAX_PUBLISHED_TRANSLATIONS",
    "published_body_translation",
    "published_object_translations",
]

MAX_PUBLISHED_TRANSLATIONS: Final = 16


def _iso_utc(ts: float | None) -> str:
    stamp = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _object_iri_for_document(conn: sqlite3.Connection, obj: Any, rendition_object: Any, *, origin: str, public_id: int) -> str:
    try:
        owner = accounts_store.AccountStore(conn).get(int(obj.account_id))
        owner_did = owner.portable_did
    except accounts_store.AccountNotFound:
        owner_did = None
    rendition_path = obj.portable_path if rendition_object is None else None
    return portable.object_portable_iri(origin, public_id, portable_did=owner_did, portable_path=rendition_path)


def _share_url_for_document(conn: sqlite3.Connection, obj: Any, rendition_object: Any, *, origin: str) -> str | None:
    token = permalinks.token_of(conn, "document", obj.document_id)
    if token is None:
        return None
    template = PRIMARY_RENDITION_TEMPLATE if rendition_object is None else rendition_object.template
    return permalinks.permalink_url(origin, token) + ("" if rendition_object is None else f"/renditions/{template}")


def _published_article_content_html(*, summary_html: str | None, title: str, share_url: str | None) -> str:
    from ..api import federation_routes

    parts: list[str] = []
    if summary_html:
        parts.append(summary_html)
    else:
        parts.append(federation_routes.published_abstract_html(federation_routes.published_abstract_paragraphs(title)))
    if share_url:
        link = _html.escape(share_url)
        parts.append(f'<p><a href="{link}">{link}</a></p>')
    return "".join(parts)


def published_object_translations(
    conn: sqlite3.Connection,
    client: sqlite3.Connection,
    *,
    origin: str,
    public_id: int,
    part: str,
    settings_lang: str | None = None,
) -> list[dict[str, Any]]:
    """Return valid FEP-22cd translations for a local public object (``Article`` or public ``Note``/``Question``) without calling any translation provider."""
    if part not in sources.PARTS:
        return []
    base_origin = origin.rstrip("/")
    canonical_iri = f"{base_origin}/ap/objects/{int(public_id)}"
    translator_iri = f"{base_origin}/ap/actors/server"

    owning = federation_store.owning_object(conn, int(public_id))
    if owning is None:
        if part != sources.PART_POST:
            return []
        note = notes_store.get_note(client, int(public_id))
        # Decision 4A: strict public-only gate; non-public notes never publish FEP-22cd translations.
        if note is None or note.deleted_at is not None or note.visibility != "public":
            return []
        post_source = sources.object_source(conn, client, origin=base_origin, iri=canonical_iri, part=sources.PART_POST, reader_account_id=0, settings_lang=settings_lang)
        if post_source is None:
            return []
        made = service.plan(post_source)
        if not made.texts:
            return []
        out: list[dict[str, Any]] = []
        for st in translations_store.list_valid(client, canonical_iri, sources.PART_POST, texts=made.texts)[:MAX_PUBLISHED_TRANSLATIONS]:
            fields = service.build_fields(post_source, made, st.texts)
            out.append(
                {
                    "language": st.target_language,
                    "name": fields["name"],
                    "summary": fields["summary"],
                    "content_html": fields["content_html"],
                    "poll_options": list(fields["poll_options"]),
                    "attachment_names": list(fields["attachment_names"]),
                    "translator_iri": translator_iri,
                    "source_updated": _iso_utc(st.source_updated_at),
                    "url": None,
                }
            )
        return out

    from ..api import federation_routes

    obj, rendition_object = owning
    if obj.withdrawn_at is not None:
        return []
    post_source = sources.object_source(conn, client, origin=base_origin, iri=canonical_iri, part=sources.PART_POST, reader_account_id=0, settings_lang=settings_lang)
    if post_source is None:
        return []
    object_iri = _object_iri_for_document(conn, obj, rendition_object, origin=base_origin, public_id=int(public_id))
    body_source = sources.object_source(conn, client, origin=base_origin, iri=canonical_iri, part=sources.PART_BODY, reader_account_id=0, settings_lang=settings_lang)
    body_plan = service.plan(body_source) if body_source is not None else None
    body_rows = translations_store.list_valid(client, canonical_iri, sources.PART_BODY, texts=body_plan.texts) if (body_plan is not None and body_plan.texts) else []

    if part == sources.PART_BODY:
        if body_source is None or body_plan is None:
            return []
        body_out: list[dict[str, Any]] = []
        for st in body_rows[:MAX_PUBLISHED_TRANSLATIONS]:
            fields = service.build_fields(body_source, body_plan, st.texts)
            body_out.append(
                {
                    "language": st.target_language,
                    "name": fields["name"],
                    "summary": fields["summary"],
                    "content_html": fields["content_html"],
                    "poll_options": [],
                    "attachment_names": [],
                    "translator_iri": translator_iri,
                    "source_updated": _iso_utc(st.source_updated_at),
                    "url": f"{object_iri}/body/translations/{st.target_language}",
                }
            )
        return body_out

    share_url = _share_url_for_document(conn, obj, rendition_object, origin=base_origin)
    body_langs = {st.target_language: st for st in body_rows}
    post_plan = service.plan(post_source)
    post_rows = translations_store.list_valid(client, canonical_iri, sources.PART_POST, texts=post_plan.texts) if post_plan.texts else []

    post_out: list[dict[str, Any]] = []
    seen_langs: set[str] = set()
    for st in post_rows:
        fields = service.build_fields(post_source, post_plan, st.texts)
        tr_name = fields["name"] or post_source.name or ""
        tr_summary_html = (fields["content_html"] or None) if post_source.content_html else None
        post_out.append(
            {
                "language": st.target_language,
                "name": fields["name"],
                "summary": tr_summary_html,
                "content_html": _published_article_content_html(summary_html=tr_summary_html, title=tr_name, share_url=share_url),
                "poll_options": [],
                "attachment_names": [],
                "translator_iri": translator_iri,
                "source_updated": _iso_utc(st.source_updated_at),
                "url": f"{object_iri}/body/translations/{st.target_language}" if st.target_language in body_langs else None,
            }
        )
        seen_langs.add(st.target_language)

    # Document Lane A zero-cost part="body" -> part="post" reuse when part="post" is absent.
    if body_source is not None and body_plan is not None:
        for bt in body_rows:
            if len(post_out) >= MAX_PUBLISHED_TRANSLATIONS:
                break
            if bt.target_language in seen_langs:
                continue
            body_fields = service.build_fields(body_source, body_plan, bt.texts)
            tr_name = body_fields["name"] or post_source.name or ""
            abstract_paras = federation_routes.published_abstract_paragraphs(body_fields["summary"])
            tr_summary_html = federation_routes.published_abstract_html(abstract_paras) or None
            tr_content_html = federation_routes._published_object_content(abstract_paras, tr_name, share_url)
            post_out.append(
                {
                    "language": bt.target_language,
                    "name": body_fields["name"],
                    "summary": tr_summary_html,
                    "content_html": tr_content_html,
                    "poll_options": [],
                    "attachment_names": [],
                    "translator_iri": translator_iri,
                    "source_updated": _iso_utc(bt.source_updated_at),
                    "url": f"{object_iri}/body/translations/{bt.target_language}",
                }
            )
            seen_langs.add(bt.target_language)

    return post_out[:MAX_PUBLISHED_TRANSLATIONS]


def published_body_translation(
    conn: sqlite3.Connection,
    client: sqlite3.Connection,
    *,
    origin: str,
    public_id: int,
    target_language: str,
    settings_lang: str | None = None,
) -> dict[str, Any] | None:
    """Return one stored ``part="body"`` translation matching ``target_language``, or ``None``."""
    items = published_object_translations(conn, client, origin=origin, public_id=public_id, part=sources.PART_BODY, settings_lang=settings_lang)
    if not items:
        return None
    matched = translations_store.match_language_tag(target_language, [str(item["language"]) for item in items])
    if matched is None:
        return None
    return next((item for item in items if item["language"] == matched), None)
