"""The translation of one object for one reader (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, items TR4 to TR6).

The steps of ``translate_source``:

1. ``decide`` tells if the reader needs a translation, from the language of the object, the preferred languages of the reader, and the script rule (``scripts``). No request goes to a service when the answer is no.
2. The texts of the object become HTML texts for the service (``markup``).
3. The stored translation of the object for the target language is used (``store.translations``; owner instruction 2026-12-13: the server keeps a translation, and each reader gets it, also a reader without the automatic translation). If there is none, the limits of the account are checked, the service gets one request, and the translation is stored.
4. The answer becomes the fields of the reply. The HTML of the service is cleaned before a page gets it.

``decide`` and ``build_fields`` have no I/O.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ..federation import remote_renditions
from ..store import translations as translations_store
from . import markup, scripts, sources
from .providers import ProviderConfig, Translated, TranslationClient, TranslationError
from .sources import Source

MODE_AUTO: Final = "auto"
MODE_MANUAL: Final = "manual"
REQUEST_MODES: Final[tuple[str, ...]] = (MODE_AUTO, MODE_MANUAL)

# The reasons of an answer without a translation.
REASON_AUTO_OFF: Final = "auto_off"
REASON_NO_TEXT: Final = "no_text"
REASON_READER_LANGUAGE: Final = "reader_language"
REASON_SAME_LANGUAGE: Final = "same_language"
REASON_LANGUAGE_UNKNOWN: Final = "language_unknown"

# The requests of one account to a service in ``RATE_WINDOW_SECONDS``. A stored answer does not count.
RATE_MAX_REQUESTS: Final = 60
RATE_WINDOW_SECONDS: Final = 60.0


class TranslationRefused(RuntimeError):
    """The server does not send the request to the service. ``code`` is ``rate_limited`` or ``daily_limit``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TranslationNotConfigured(RuntimeError):
    """No external translation provider is configured and neither Tier 1 nor Tier 2 matched."""


@dataclass(frozen=True, slots=True)
class Decision:
    """``translate`` false: ``reason`` tells why. ``translate`` true: ``source`` is the language of the text for the service, or ``None`` when the service must detect it."""

    translate: bool
    reason: str | None = None
    source: str | None = None


def primary(tag: str) -> str:
    return tag.strip().lower().replace("_", "-").split("-", 1)[0]


def source_text(source: Source) -> str:
    """All visible text of the object, for the script rule."""
    parts = [markup.prose_text(source.content_html), source.name or "", source.summary or "", *source.poll_options, *(name or "" for name in source.attachment_names)]
    return " ".join(part for part in parts if part)


def named_language(source: Source) -> str | None:
    """The language that the object names, or ``None``. A language that the text cannot have (the script rule) is a wrong label: the text then has no known language."""
    return source.language if source.language and scripts.can_be(source_text(source), source.language) is not False else None


def decide(source: Source, *, languages: Sequence[str], auto_mode: str, request_mode: str) -> Decision:
    """Tell if the reader gets a translation of ``source``. ``languages`` is the preferred list of the reader (not empty); its first item is the target language.

    A manual request translates each text that is not in the target language. An automatic request translates only when the text is surely not in a language that the reader reads: with ``unlisted`` these are all languages of the list, with ``not_first`` only the first one.
    """
    text = source_text(source)
    if not scripts.has_letters(text):
        return Decision(False, REASON_NO_TEXT)
    target = languages[0]
    named = named_language(source)
    if request_mode == MODE_MANUAL:
        if named is not None and primary(named) == primary(target):
            return Decision(False, REASON_SAME_LANGUAGE)
        return Decision(True, source=named)
    if auto_mode == translations_store.AUTO_OFF:
        return Decision(False, REASON_AUTO_OFF)
    read = [target] if auto_mode == translations_store.AUTO_NOT_FIRST else list(languages)
    if named is not None:
        if primary(named) in {primary(language) for language in read}:
            return Decision(False, REASON_READER_LANGUAGE)
        return Decision(True, source=named)
    if scripts.outside_all(text, read):
        return Decision(True, source=None)
    return Decision(False, REASON_LANGUAGE_UNKNOWN)


@dataclass(frozen=True, slots=True)
class _Plan:
    """The texts of a request and the place of each one in the reply."""

    texts: tuple[str, ...]
    # The parts of the content: ``(index of the text or None, HTML that stays)``.
    content_parts: tuple[tuple[int | None, str], ...]
    name_index: int | None
    summary_index: int | None
    poll_indexes: tuple[int | None, ...]
    attachment_indexes: tuple[int | None, ...]
    lead_mentions: tuple[dict[str, Any], ...]


def plan(source: Source) -> _Plan:
    """The HTML texts that go to the service. The leading mention row of a post does not go: the reader keeps it as it is."""
    from ..federation.lead_mentions import split_lead_mentions

    texts: list[str] = []

    def add(text: str) -> int:
        texts.append(text)
        return len(texts) - 1

    def add_plain(value: str | None) -> int | None:
        return add(markup.plain_to_html(value)) if value and scripts.has_letters(value) else None

    if source.long:
        mentions: list[dict[str, Any]] = []
        rest = source.content_html
        pieces = markup.split_for_translation(markup.protect(rest))
    else:
        mentions, rest = split_lead_mentions(source.content_html or "")
        protected = markup.protect(rest)
        pieces = [(markup.has_prose(protected), protected)] if protected else []
    content_parts = tuple((add(piece), "") if wanted else (None, piece) for wanted, piece in pieces)
    name_index = add_plain(source.name)
    summary_index = add_plain(source.summary)
    poll_indexes = tuple(add_plain(option) for option in source.poll_options)
    attachment_indexes = tuple(add_plain(name) for name in source.attachment_names)
    return _Plan(texts=tuple(texts), content_parts=content_parts, name_index=name_index, summary_index=summary_index, poll_indexes=poll_indexes, attachment_indexes=attachment_indexes, lead_mentions=tuple(mentions))


def build_fields(source: Source, made: _Plan, translated: Sequence[str]) -> dict[str, Any]:
    """The fields of the reply from the texts of the service. ``content_html`` is clean HTML without the leading mention row; ``segments`` and ``plain_text`` are the forms of the same body that the pages show (``opinions.text_segments``, ``usercontent.remote_item_text``)."""
    from ..api import usercontent
    from ..federation.opinions import text_segments

    def plain(index: int | None, original: str | None) -> str | None:
        return original if index is None else (markup.html_to_plain(translated[index]) or original)

    body = "".join(kept if index is None else translated[index] for index, kept in made.content_parts)
    content_html = "" if not body else clean_document_html(body) if source.long else usercontent.sanitize_remote_html(body)
    return {
        "name": plain(made.name_index, source.name),
        "summary": plain(made.summary_index, source.summary),
        "content_html": content_html,
        "plain_text": "" if source.long else usercontent.remote_item_text(content_html),
        "segments": [] if source.long else text_segments(content_html),
        "lead_mentions": list(made.lead_mentions),
        "poll_options": [plain(index, original) for index, original in zip(made.poll_indexes, source.poll_options, strict=True)],
        "attachment_names": [plain(index, original) for index, original in zip(made.attachment_indexes, source.attachment_names, strict=True)],
    }


def clean_document_html(body: str) -> str:
    """Clean the translated body of a document. The body came from the compiler of this server and then from a translation service: the elements and the attributes of the compiled body stay (``class`` and ``id`` carry its layout and its footnote links), and no script, style, or event attribute passes."""
    import nh3

    attributes = {tag: set(names) for tag, names in nh3.ALLOWED_ATTRIBUTES.items()}
    attributes["*"] = {"class", "id", "title", "lang", "dir"}
    return nh3.clean(body, attributes=attributes, url_schemes={"http", "https", "mailto"})


class RateLimiter:
    """The requests of each account to a service in a sliding time window. One object for one process."""

    def __init__(self, *, limit: int = RATE_MAX_REQUESTS, window: float = RATE_WINDOW_SECONDS) -> None:
        self._limit = limit
        self._window = window
        self._hits: dict[int, list[float]] = {}

    def allow(self, account_id: int, *, now: float | None = None) -> bool:
        stamp = time.monotonic() if now is None else now
        hits = [hit for hit in self._hits.get(account_id, []) if stamp - hit < self._window]
        if len(hits) >= self._limit:
            self._hits[account_id] = hits
            return False
        hits.append(stamp)
        self._hits[account_id] = hits
        return True


@dataclass(frozen=True, slots=True)
class Outcome:
    """The result of ``translate_source``. ``translated`` false: ``reason`` tells why, and ``fields`` is ``None``."""

    translated: bool
    reason: str | None
    provider: str | None
    source_language: str | None
    target_language: str
    detected: bool
    cached: bool
    fields: dict[str, Any] | None
    origin: str = "provider"


# One request to the service for one object and one target language at a time: a second reader of the same post waits for the first answer.
_in_flight: dict[str, asyncio.Lock] = {}
COALESCE_UPDATE_DELAY_SECONDS: Final = 60.0


def _remote_post_fields(source: Source, made: _Plan, rem_tr: translations_store.RemoteObjectTranslation) -> dict[str, Any]:
    from ..api import usercontent
    from ..federation.lead_mentions import split_lead_mentions
    from ..federation.opinions import text_segments

    mentions, body = split_lead_mentions(rem_tr.content_html or "")
    content_html = "" if not (body or rem_tr.content_html) else usercontent.sanitize_remote_html(body or rem_tr.content_html)
    lead = list(mentions) if mentions else list(made.lead_mentions)
    poll_options = list(rem_tr.poll_options) if len(rem_tr.poll_options) == len(source.poll_options) else list(source.poll_options)
    if len(rem_tr.attachment_names) == len(source.attachment_names):
        attachment_names = [t if t is not None else orig for t, orig in zip(rem_tr.attachment_names, source.attachment_names, strict=True)]
    else:
        attachment_names = list(source.attachment_names)
    return {
        "name": rem_tr.name if rem_tr.name is not None else source.name,
        "summary": rem_tr.summary if rem_tr.summary is not None else source.summary,
        "content_html": content_html,
        "plain_text": usercontent.remote_item_text(content_html),
        "segments": text_segments(content_html),
        "lead_mentions": lead,
        "poll_options": poll_options,
        "attachment_names": attachment_names,
    }


def _enqueue_coalesced_note_update(client: sqlite3.Connection, *, account_id: int, note_public_id: int, now: float) -> None:
    pending = client.execute(
        "SELECT id FROM federation_client_outbox WHERE kind='update_note' AND ref_id=? AND status='pending' LIMIT 1",
        (int(note_public_id),),
    ).fetchone()
    if pending is not None:
        return
    client.execute(
        "INSERT INTO federation_client_outbox (account_id, kind, target_iri, ref_id, status, lease_until, created_at, payload_json) VALUES (?, 'update_note', NULL, ?, 'pending', ?, ?, NULL)",
        (int(account_id), int(note_public_id), now + COALESCE_UPDATE_DELAY_SECONDS, now),
    )


def _enqueue_coalesced_object_update(conn: sqlite3.Connection, *, account_id: int, object_public_id: int, now: float) -> None:
    pending = conn.execute(
        "SELECT id FROM federation_outbox WHERE object_public_id=? AND kind='update' AND status='pending' LIMIT 1",
        (int(object_public_id),),
    ).fetchone()
    if pending is not None:
        return
    conn.execute(
        "INSERT INTO federation_outbox (account_id, kind, object_public_id, status, lease_until, created_at) VALUES (?, 'update', ?, 'pending', ?, ?)",
        (int(account_id), int(object_public_id), now + COALESCE_UPDATE_DELAY_SECONDS, now),
    )


def _tier1_remote_post(
    source: Source,
    *,
    account_id: int,
    target: str,
    open_client_db: Callable[[], sqlite3.Connection],
) -> translations_store.RemoteObjectTranslation | None:
    if source.local_public_id is not None or source.part != sources.PART_POST:
        return None
    scope_key = translations_store.scope_key_for(is_public=(source.visibility == "public"), account_id=account_id)
    conn = open_client_db()
    try:
        return translations_store.get_remote(conn, scope_key, source.iri, target)
    finally:
        conn.close()


def _tier1_remote_rendition_cached(
    source: Source,
    *,
    target: str,
    open_db: Callable[[], sqlite3.Connection] | None,
) -> remote_renditions.RemoteRenditionTranslation | None:
    if open_db is None or source.remote_body_iri is None or not source.remote_body_hash or source.part != sources.PART_BODY:
        return None
    conn = open_db()
    try:
        return remote_renditions.get_translation(conn, source.iri, target, body_hash=source.remote_body_hash)
    finally:
        conn.close()


def _store_tier1_remote_rendition(
    source: Source,
    *,
    target_language: str,
    probe_tr: dict[str, Any],
    open_db: Callable[[], sqlite3.Connection] | None,
    now: float,
) -> remote_renditions.RemoteRenditionTranslation | None:
    if open_db is None or not source.remote_body_hash:
        return None
    if probe_tr.get("body_hash") != source.remote_body_hash:
        return None
    raw_html = probe_tr.get("content_html")
    if not isinstance(raw_html, str):
        return None
    cleaned_html = clean_document_html(raw_html)
    name = probe_tr.get("name")
    summary = probe_tr.get("summary")
    source_updated = probe_tr.get("source_updated")
    translator_iri = probe_tr.get("translator_iri")
    conn = open_db()
    try:
        saved = remote_renditions.put_translation(
            conn,
            iri=source.iri,
            target_language=target_language,
            body_hash=source.remote_body_hash,
            source_updated=str(source_updated) if isinstance(source_updated, str) else None,
            translator_iri=str(translator_iri) if isinstance(translator_iri, str) else None,
            name=str(name) if isinstance(name, str) else None,
            summary=str(summary) if isinstance(summary, str) else None,
            body_html=cleaned_html,
            fetched_at=now,
        )
        conn.commit()
        return saved
    finally:
        conn.close()


async def translate_source(
    source: Source,
    *,
    account_id: int,
    languages: Sequence[str],
    auto_mode: str,
    request_mode: str,
    config: ProviderConfig | None,
    open_client_db: Callable[[], sqlite3.Connection],
    daily_characters: int,
    limiter: RateLimiter,
    transport: Any = None,
    now: Callable[[], float] = time.time,
    open_db: Callable[[], sqlite3.Connection] | None = None,
    data_dir: str | Path | None = None,
    remote_body_probe: Callable[[str, str], dict[str, Any] | None] | None = None,
) -> Outcome:
    """Translate ``source`` into the first language of ``languages`` for the account, or tell why not.

    Lookup order:
    1. Tier 1 (``origin="publisher"``): ``remote_object_translations`` or ``remote_rendition_translations`` (+ single signed Lane B probe). Zero provider cost, rate-limit, or usage.
    2. Tier 2 (``origin="cache"``): ``stored_translations`` (public) or ``private_translations`` (non-public, per-account).
    3. Tier 3 (``origin="provider"``): local DeepL/Google/Azure/LibreTranslate fallback (refuses ``mode="auto"`` on non-public items; stores non-public in ``private_translations``, public in ``stored_translations`` + 60s coalesced ``Update``).
    """
    target = languages[0]

    def not_translated(reason: str | None, *, source_language: str | None = None, cached: bool = False) -> Outcome:
        return Outcome(False, reason, None, source_language if source_language is not None else source.language, target, False, cached, None)

    # Decision 4A: automatic translation is disabled on non-public items.
    if source.visibility != "public" and request_mode == MODE_AUTO:
        return not_translated(REASON_AUTO_OFF)

    decision = decide(source, languages=languages, auto_mode=auto_mode, request_mode=request_mode)
    stored_only = not decision.translate and request_mode == MODE_AUTO and decision.reason in (REASON_AUTO_OFF, REASON_LANGUAGE_UNKNOWN)
    if not decision.translate and not stored_only:
        return not_translated(decision.reason)
    made = plan(source)
    if not made.texts:
        return not_translated(REASON_NO_TEXT)
    named = named_language(source)

    def _language_gate(found_lang: str | None, *, cached: bool) -> Outcome | None:
        if found_lang is None:
            if stored_only:
                return not_translated(decision.reason, cached=cached)
            return None
        detected = named is None
        if detected and scripts.can_be(source_text(source), found_lang) is False:
            return not_translated(REASON_LANGUAGE_UNKNOWN, cached=cached)
        if detected or stored_only:
            read = [target] if request_mode == MODE_MANUAL or auto_mode == translations_store.AUTO_NOT_FIRST else list(languages)
            if primary(found_lang) in {primary(language) for language in read}:
                return not_translated(REASON_SAME_LANGUAGE if request_mode == MODE_MANUAL else REASON_READER_LANGUAGE, source_language=found_lang, cached=cached)
        return None

    # --- Tier 1: Publisher-supplied translations (0 provider cost / rate-limit / usage) ---
    rem_post = await asyncio.to_thread(_tier1_remote_post, source, account_id=account_id, target=target, open_client_db=open_client_db)
    if rem_post is not None:
        gated = _language_gate(named, cached=True)
        if gated is not None:
            return gated
        return Outcome(
            True,
            None,
            rem_post.origin,
            named,
            rem_post.target_language,
            False,
            True,
            _remote_post_fields(source, made, rem_post),
            origin="publisher",
        )

    if source.remote_body_iri is not None and source.part == sources.PART_BODY:
        rem_rend = await asyncio.to_thread(_tier1_remote_rendition_cached, source, target=target, open_db=open_db)
        from_cache = rem_rend is not None
        if rem_rend is None and source.remote_body_hash:
            manifest = remote_renditions.parse_translations_manifest(source.remote_translations_manifest)
            matched_lang = translations_store.match_language_tag(target, [str(entry["inLanguage"]) for entry in manifest])
            if matched_lang is not None:
                probe_fn = remote_body_probe
                if probe_fn is None and data_dir is not None:
                    from ..api import federation_internal

                    def _default_probe(body_iri: str, lang: str) -> dict[str, Any] | None:
                        return federation_internal.remote_body_translation(body_iri, lang, data_dir=data_dir)

                    probe_fn = _default_probe
                if probe_fn is not None:
                    probe = await asyncio.to_thread(probe_fn, source.remote_body_iri, matched_lang)
                    if isinstance(probe, dict) and probe.get("status") == "found" and isinstance(probe.get("translation"), dict):
                        rem_rend = await asyncio.to_thread(
                            _store_tier1_remote_rendition,
                            source,
                            target_language=str(probe["translation"].get("language") or matched_lang),
                            probe_tr=probe["translation"],
                            open_db=open_db,
                            now=now(),
                        )
        if rem_rend is not None:
            gated = _language_gate(named, cached=from_cache)
            if gated is not None:
                return gated
            return Outcome(
                True,
                None,
                "fep22cd",
                named,
                rem_rend.target_language,
                False,
                from_cache,
                {
                    "name": rem_rend.name if rem_rend.name is not None else source.name,
                    "summary": rem_rend.summary,
                    "content_html": clean_document_html(rem_rend.body_html),
                    "plain_text": "",
                    "segments": [],
                    "lead_mentions": [],
                    "poll_options": [],
                    "attachment_names": [],
                },
                origin="publisher",
            )

    # --- Tier 2 (cache) and Tier 3 (provider) ---
    if stored_only:
        stored = await asyncio.to_thread(_stored, source, target, made.texts, account_id, open_client_db, now)
        if stored is None:
            return not_translated(decision.reason)
        answer, cached, origin = stored, True, "cache"
    else:
        scope_tag = "public" if source.visibility == "public" else str(account_id)
        key = f"{scope_tag}\n{source.part}\n{target.lower()}\n{source.iri}"
        lock = _in_flight.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                answer, cached, origin = await _answer(
                    source,
                    made.texts,
                    target=target,
                    named=decision.source,
                    account_id=account_id,
                    config=config,
                    open_client_db=open_client_db,
                    open_db=open_db,
                    daily_characters=daily_characters,
                    limiter=limiter,
                    transport=transport,
                    now=now,
                )
        finally:
            if not lock.locked():
                _in_flight.pop(key, None)

    found = answer.source_language or named
    gated = _language_gate(found, cached=cached)
    if gated is not None:
        return gated
    detected = found is not None and named is None
    return Outcome(True, None, answer.provider, found, target, detected, cached, build_fields(source, made, answer.texts), origin=origin)


def _stored(
    source: Source,
    target: str,
    texts: Sequence[str],
    account_id: int,
    open_client_db: Callable[[], sqlite3.Connection],
    now: Callable[[], float],
) -> translations_store.StoredTranslation | None:
    conn = open_client_db()
    try:
        if source.visibility == "public":
            found = translations_store.get(conn, source.iri, source.part, target, texts=texts, now=now())
        else:
            found = translations_store.get_private(conn, account_id, source.iri, source.part, target, texts=texts, now=now())
        conn.commit()
        return found
    finally:
        conn.close()


async def _answer(
    source: Source,
    texts: Sequence[str],
    *,
    target: str,
    named: str | None,
    account_id: int,
    config: ProviderConfig | None,
    open_client_db: Callable[[], sqlite3.Connection],
    open_db: Callable[[], sqlite3.Connection] | None,
    daily_characters: int,
    limiter: RateLimiter,
    transport: Any,
    now: Callable[[], float],
) -> tuple[translations_store.StoredTranslation, bool, str]:
    """The stored translation of the object, or a new one from the service (then stored). Returns ``(stored, cached, origin)``."""
    characters = sum(len(text) for text in texts)

    def read() -> tuple[translations_store.StoredTranslation | None, int]:
        conn = open_client_db()
        try:
            if source.visibility == "public":
                found = translations_store.get(conn, source.iri, source.part, target, texts=texts, now=now())
            else:
                found = translations_store.get_private(conn, account_id, source.iri, source.part, target, texts=texts, now=now())
            used = 0 if found is not None else translations_store.characters_today(conn, account_id, now=now())
            conn.commit()
            return found, used
        finally:
            conn.close()

    found, used = await asyncio.to_thread(read)
    if found is not None:
        return found, True, "cache"
    if config is None:
        raise TranslationNotConfigured("translation_not_configured")
    if daily_characters > 0 and used + characters > daily_characters:
        raise TranslationRefused("daily_limit")
    if not limiter.allow(account_id):
        raise TranslationRefused("rate_limited")
    client = TranslationClient(config, transport=transport)
    result: list[Translated] = await client.translate(list(texts), target=target, source=named, plain_text=source_text(source))
    reported = next((item.source_language for item in result if item.source_language), None) or named

    def write() -> translations_store.StoredTranslation:
        stamp = now()
        conn = open_client_db()
        try:
            if source.visibility != "public":
                stored = translations_store.put_private(
                    conn,
                    account_id,
                    source.iri,
                    source.part,
                    target,
                    source_texts=texts,
                    provider=config.provider,
                    source_language=reported,
                    texts=[item.text for item in result],
                    characters=characters,
                    now=stamp,
                )
            else:
                stored = translations_store.put(
                    conn,
                    source.iri,
                    source.part,
                    target,
                    source_texts=texts,
                    provider=config.provider,
                    source_language=reported,
                    texts=[item.text for item in result],
                    characters=characters,
                    now=stamp,
                    source_updated_at=stamp,
                )
                if source.local_kind == "note" and source.local_public_id is not None and source.local_account_id is not None:
                    _enqueue_coalesced_note_update(conn, account_id=source.local_account_id, note_public_id=source.local_public_id, now=stamp)
            translations_store.record_use(conn, account_id=account_id, provider=config.provider, characters=characters, now=stamp)
            conn.commit()
        finally:
            conn.close()
        if source.visibility == "public" and source.local_kind == "object" and source.local_public_id is not None and source.local_account_id is not None and open_db is not None:
            main_conn = open_db()
            try:
                _enqueue_coalesced_object_update(main_conn, account_id=source.local_account_id, object_public_id=source.local_public_id, now=stamp)
                main_conn.commit()
            finally:
                main_conn.close()
        return stored

    return await asyncio.to_thread(write), False, "provider"


def sweep_stored(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str, settings_lang: str | None) -> int:
    """Delete the stored translations whose object is not on this server now, and commit ``client``: a post of another server without a timeline item or an opinion, and an object of this server that is deleted, withdrawn, or not public (``sources.object_source`` gives nothing for it). A translation is kept while its object is here; it has no time limit."""
    prefix = origin.rstrip("/") + "/"
    removed = translations_store.delete_without_remote_object(client, local_prefix=prefix)
    for iri, part in translations_store.local_objects(client, local_prefix=prefix):
        if sources.object_source(conn, client, origin=origin, iri=iri, part=part, reader_account_id=0, settings_lang=settings_lang) is None:
            removed += translations_store.delete_object(client, iri)
    removed += translations_store.sweep_remote(client, local_prefix=prefix)
    client.commit()
    return removed


__all__ = [
    "COALESCE_UPDATE_DELAY_SECONDS",
    "MODE_AUTO",
    "MODE_MANUAL",
    "REQUEST_MODES",
    "Decision",
    "Outcome",
    "RateLimiter",
    "TranslationError",
    "TranslationNotConfigured",
    "TranslationRefused",
    "build_fields",
    "decide",
    "named_language",
    "plan",
    "primary",
    "sweep_stored",
    "translate_source",
]
