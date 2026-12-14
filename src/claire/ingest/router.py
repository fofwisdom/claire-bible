"""입력 라우팅 — payload 를 적절한 fetcher 로 보내 Document 를 만든다.

사이트 규칙은 켜진 플러그인의 레지스트리 항목에서만 온다(docs/implementation/INGESTION.md §2.2). 공유 링크(share.google 등)는 project plugin claire.share_link가 해석해 ``reroute``로 다시 라우팅한다. fetch 함수들은 lazy 하게 호출되므로 무거운 의존성(scrapling 등)은 필요할 때만 로드된다.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from ..ontology.base import Document

_URL_RE = re.compile(r"https?://[^\s)\]\}<>\"']+")
_LOCAL_DOCUMENT_SUFFIXES = (".pdf", ".odt", ".docx", ".md", ".txt", ".markdown", ".rst", ".adoc", ".asciidoc", ".html", ".htm")


def extract_shared_url(payload: str) -> str | None:
    """'제목 + 링크' 형태(모바일/데스크톱 공유)로 들어온 텍스트에서 URL 을 뽑는다.

    모바일 브라우저·앱의 '공유'는 보통 「기사 제목 … <URL>」처럼 본문 끝에 URL 을 붙여 보낸다. 이때 텍스트가 http 로 시작하지 않아 그동안 순수 메모(text)로 적재돼 링크가 fetch 되지 않았다(실관측: url=None 90자 thin 노드). **마지막 토큰이 URL** 일 때만 그 자료를 가리키는 공유로 보고 추출한다(본문 중간 링크가 섞인 일반 메모는 text 유지).
    """
    t = (payload or "").strip()
    if not t or t.lower().startswith(("http://", "https://")):
        return None
    tokens = t.split()
    if not tokens:
        return None
    last = tokens[-1].rstrip(".,;)。")
    m = _URL_RE.fullmatch(last)
    return m.group(0) if m else None


def classify(payload: str) -> str:
    """payload → 라우팅 종류. telegram_bot.classify_input 과 정합.

    종류: 레지스트리 fetcher 항목 이름(예: video, youtube, share_link) | web | text. A local path or a ``file://`` URL is ``text``: only ``local_file_fetcher`` (the operator CLI) reads a local file.
    """
    from .registry import registry
    return registry.classify(payload)


def _clean_url(url_candidate: str) -> str:
    """URL 문자열 뒤에 공백이나 트레일링 텍스트/디렉티브가 섞여 있는 경우 순수 URL만 추출."""
    t = (url_candidate or "").strip()
    if not t.lower().startswith(("http://", "https://")):
        return t
    tokens = t.split()
    if len(tokens) > 1:
        first = tokens[0].rstrip(".,;)。")
        m = _URL_RE.fullmatch(first)
        if m:
            return m.group(0)
    return t


def fetch(payload: str, *, full_content: bool = False, _depth: int = 0) -> Document:
    """라우팅 + fetch. ``_depth``는 ``claire.plugin_sdk.reroute``의 재라우팅 깊이(최대 2단계).

    This router never reads a local file: a payload that names a local path or a ``file://`` URL becomes a text note (``fetch_text``), and the disk is not examined. Every network entry point (HTTP API, MCP, Telegram, feeds, plugins through ``reroute``) and every refetch uses this function.
    """
    t = payload.strip()
    # '제목 + 트레일링 링크' 공유 텍스트면 URL 을 실제 자료로 취급해 fetch.
    if not t.lower().startswith(("http://", "https://")):
        shared = extract_shared_url(t)
        if shared:
            t = shared
    kind = classify(t)

    if t.lower().startswith(("http://", "https://")):
        t = _clean_url(t)

    def _call_fetcher(fn, *args, **kwargs):
        try:
            return fn(*args, full_content=full_content, **kwargs)
        except TypeError:
            return fn(*args, **kwargs)

    from .registry import registry
    fetcher_cls = registry.get_fetcher(t)
    if fetcher_cls is not None:
        return _call_fetcher(fetcher_cls.fetch, t)

    if kind == "video":
        from .fetchers.video import fetch_video

        return _call_fetcher(fetch_video, t)

    if kind == "web":
        from .fetchers.web import fetch_web

        return _call_fetcher(fetch_web, t)

    from .fetchers.textfile import fetch_text

    return _call_fetcher(fetch_text, t)


def local_file_path(payload: str) -> str | None:
    """The local path that an operator payload names: a ``file://`` URL, or an existing path with a path separator or a document suffix. ``None`` for any other payload."""
    t = (payload or "").strip()
    if not t:
        return None
    if t.startswith("file://"):
        return t.removeprefix("file://")
    if (os.path.sep in t or t.lower().endswith(_LOCAL_DOCUMENT_SUFFIXES)) and os.path.exists(t):
        return t
    return None


def local_file_fetcher(path: str):
    """The fetch function of the operator CLI for one local file that the operator named (``local_file_path``).

    Only a CLI command that ingests a payload typed by the operator on the host gives this function to ``pipeline.ingest`` (``fetch_fn``). A network entry point never uses it: ``fetch`` has no local file route.
    """
    from .fetchers.textfile import fetch_file

    def _fetch(payload: str, *, full_content: bool = False) -> Document:
        del payload
        return fetch_file(path, full_content=full_content)

    return _fetch


def require_http_source(payload: str | None) -> str:
    """Return ``payload`` when it is an http(s) URL. A refetch of a stored source uses this check, so that a stored ``file://`` URL or a stored path is never read. Raise ``FetchError`` for any other value."""
    from .fetchers.base import FetchError

    t = (payload or "").strip()
    if not t.lower().startswith(("http://", "https://")):
        raise FetchError("refetch needs an http(s) source URL; the stored source is not an http(s) URL")
    return t


def kept_file_fetcher(data_dir: Path, file_ref: str):
    """A fetch function for one inbound file that the server kept in ``data_dir/raw`` (``IngestService.save_inbound_file``), for the first ingest and for a replay of its ``raw_inbox`` row.

    The function reads only ``file_ref``, and only when ``file_ref`` resolves to a regular file inside ``data_dir/raw``. The ``.odt`` sibling rule of ``fetch_file`` does not apply. Raise ``FetchError`` for any other path.
    """
    from .fetchers.base import FetchError
    from .fetchers.textfile import MAX_STAGE_FILE_BYTES, fetch_file_bytes
    from .queue_manager import _safe_raw_file_path

    def _fetch(payload: str, *, full_content: bool = False) -> Document:
        if (payload or "").strip() != (file_ref or "").strip():
            raise FetchError("the payload is not the kept inbound file")
        path = _safe_raw_file_path(Path(data_dir), file_ref)
        if path is None:
            raise FetchError("the kept inbound file is not in the raw folder of the server")
        size = path.stat().st_size
        if size > MAX_STAGE_FILE_BYTES:
            raise FetchError(f"file exceeds size limit ({size} > {MAX_STAGE_FILE_BYTES} bytes)")
        return fetch_file_bytes(path.read_bytes(), filename=path.name, full_content=full_content)

    return _fetch
