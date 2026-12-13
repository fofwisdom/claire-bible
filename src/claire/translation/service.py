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
from typing import Any, Final

from ..store import translations as translations_store
from . import markup, scripts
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


# One request to the service for one object and one target language at a time: a second reader of the same post waits for the first answer.
_in_flight: dict[str, asyncio.Lock] = {}


async def translate_source(
    source: Source,
    *,
    account_id: int,
    languages: Sequence[str],
    auto_mode: str,
    request_mode: str,
    config: ProviderConfig,
    open_client_db: Callable[[], sqlite3.Connection],
    daily_characters: int,
    limiter: RateLimiter,
    transport: Any = None,
    now: Callable[[], float] = time.time,
) -> Outcome:
    """Translate ``source`` into the first language of ``languages`` for the account, or tell why not. ``TranslationRefused`` for a limit of the account; ``providers.TranslationError`` for a failure of the service.

    An automatic request of a reader without the automatic translation (``off``), or for an object without a known language, sends nothing to the service. It still gives the stored translation of the object, when another reader got one and the reader does not read its source language.
    """
    target = languages[0]
    decision = decide(source, languages=languages, auto_mode=auto_mode, request_mode=request_mode)

    def not_translated(reason: str | None, *, source_language: str | None = None, cached: bool = False) -> Outcome:
        return Outcome(False, reason, None, source_language if source_language is not None else source.language, target, False, cached, None)

    stored_only = not decision.translate and request_mode == MODE_AUTO and decision.reason in (REASON_AUTO_OFF, REASON_LANGUAGE_UNKNOWN)
    if not decision.translate and not stored_only:
        return not_translated(decision.reason)
    made = plan(source)
    if not made.texts:
        return not_translated(REASON_NO_TEXT)
    named = named_language(source)
    if stored_only:
        stored = await asyncio.to_thread(_stored, source, target, made.texts, open_client_db, now)
        if stored is None:
            return not_translated(decision.reason)
        answer, cached = stored, True
    else:
        key = f"{source.part}\n{target.lower()}\n{source.iri}"
        lock = _in_flight.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                answer, cached = await _answer(source, made.texts, target=target, named=decision.source, account_id=account_id, config=config, open_client_db=open_client_db, daily_characters=daily_characters, limiter=limiter, transport=transport, now=now)
        finally:
            if not lock.locked():
                _in_flight.pop(key, None)
    found = answer.source_language or named
    if found is None:
        if stored_only:
            # A stored translation without a source language: the server cannot tell that the reader needs it. The button gives it.
            return not_translated(decision.reason, cached=cached)
        return Outcome(True, None, answer.provider, None, target, False, cached, build_fields(source, made, answer.texts))
    detected = named is None
    if detected and scripts.can_be(source_text(source), found) is False:
        # A detected language that the text cannot have (the script rule) is an error of the detection: its translation is not usable.
        return not_translated(REASON_LANGUAGE_UNKNOWN, cached=cached)
    if detected or stored_only:
        # A text in a language that the reader reads needs no translation. With ``off`` a stored translation shows as with ``unlisted``.
        read = [target] if request_mode == MODE_MANUAL or auto_mode == translations_store.AUTO_NOT_FIRST else list(languages)
        if primary(found) in {primary(language) for language in read}:
            return not_translated(REASON_SAME_LANGUAGE if request_mode == MODE_MANUAL else REASON_READER_LANGUAGE, source_language=found, cached=cached)
    return Outcome(True, None, answer.provider, found, target, detected, cached, build_fields(source, made, answer.texts))


def _stored(source: Source, target: str, texts: Sequence[str], open_client_db: Callable[[], sqlite3.Connection], now: Callable[[], float]) -> translations_store.StoredTranslation | None:
    conn = open_client_db()
    try:
        found = translations_store.get(conn, source.iri, source.part, target, texts=texts, now=now())
        conn.commit()
        return found
    finally:
        conn.close()


async def _answer(source: Source, texts: Sequence[str], *, target: str, named: str | None, account_id: int, config: ProviderConfig, open_client_db: Callable[[], sqlite3.Connection], daily_characters: int, limiter: RateLimiter, transport: Any, now: Callable[[], float]) -> tuple[translations_store.StoredTranslation, bool]:
    """The stored translation of the object, or a new one from the service (then stored). The second value is true for a stored one."""
    characters = sum(len(text) for text in texts)

    def read() -> tuple[translations_store.StoredTranslation | None, int]:
        conn = open_client_db()
        try:
            found = translations_store.get(conn, source.iri, source.part, target, texts=texts, now=now())
            used = 0 if found is not None else translations_store.characters_today(conn, account_id, now=now())
            conn.commit()
            return found, used
        finally:
            conn.close()

    found, used = await asyncio.to_thread(read)
    if found is not None:
        return found, True
    if daily_characters > 0 and used + characters > daily_characters:
        raise TranslationRefused("daily_limit")
    if not limiter.allow(account_id):
        raise TranslationRefused("rate_limited")
    client = TranslationClient(config, transport=transport)
    result: list[Translated] = await client.translate(list(texts), target=target, source=named, plain_text=source_text(source))
    reported = next((item.source_language for item in result if item.source_language), None) or named

    def write() -> translations_store.StoredTranslation:
        conn = open_client_db()
        try:
            stored = translations_store.put(conn, source.iri, source.part, target, source_texts=texts, provider=config.provider, source_language=reported, texts=[item.text for item in result], characters=characters, now=now())
            translations_store.record_use(conn, account_id=account_id, provider=config.provider, characters=characters, now=now())
            conn.commit()
            return stored
        finally:
            conn.close()

    return await asyncio.to_thread(write), False


def sweep_stored(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str, settings_lang: str | None) -> int:
    """Delete the stored translations whose object is not on this server now, and commit ``client``: a post of another server without a timeline item or an opinion, and an object of this server that is deleted, withdrawn, or not public (``sources.object_source`` gives nothing for it). A translation is kept while its object is here; it has no time limit."""
    from . import sources

    prefix = origin.rstrip("/") + "/"
    removed = translations_store.delete_without_remote_object(client, local_prefix=prefix)
    for iri, part in translations_store.local_objects(client, local_prefix=prefix):
        if sources.object_source(conn, client, origin=origin, iri=iri, part=part, reader_account_id=0, settings_lang=settings_lang) is None:
            removed += translations_store.delete_object(client, iri)
    client.commit()
    return removed


__all__ = [
    "MODE_AUTO",
    "MODE_MANUAL",
    "REQUEST_MODES",
    "Decision",
    "Outcome",
    "RateLimiter",
    "TranslationError",
    "TranslationRefused",
    "build_fields",
    "decide",
    "named_language",
    "plan",
    "primary",
    "sweep_stored",
    "translate_source",
]
