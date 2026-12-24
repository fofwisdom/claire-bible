"""온톨로지의 코어 데이터 모델 (Pydantic v2).

advisor 조언: per-type 클래스 대신 단일 Entity/Relation + 검증되는 type 필드. LLM 이 enum 밖 타입을 내면 provisional=True 로 보관(정보 손실 없음), 나중에 코드로 승격.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field
from slugify import slugify

from .types import EntityType, RelationType


def _now() -> float:
    return time.time()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# The form of a document ID that ``new_id("doc")`` makes. A path or a request that names a document checks it with ``is_document_id``.
DOCUMENT_ID_RE = re.compile(r"doc_[0-9a-f]{12}")


def is_document_id(value: object) -> bool:
    """True when ``value`` has the form of a document ID (``doc_`` and 12 lowercase hexadecimal digits)."""
    return isinstance(value, str) and DOCUMENT_ID_RE.fullmatch(value) is not None


def normalize_name(name: str) -> str:
    """엔티티 해소용 정규화 키. 대소문자/공백 차이 + 양끝 구두점 노이즈를 흡수.

    추출 시 흔히 끼는 양끝 괄호/따옴표/마침표(예: "Scrapling]" → "scrapling")를 벗겨 같은 대상이 갈라지지 않게 한다. 내부 구두점(GPT-4 의 '-')은 보존.
    """
    s = re.sub(r"\s+", " ", name.strip().casefold())
    return s.strip("\"'`[](){}<>.,;:!?·…")


_COLON_NON_URL_RE = re.compile(r"\s*[:：]\s*(?!//)")


def canonical_punct_norm(name: str) -> str:
    """Return ``normalize_name(name)`` with colon spacing normalized outside URL schemes."""
    s = normalize_name(name)
    if not s:
        return ""
    s = _COLON_NON_URL_RE.sub(": ", s).strip()
    return re.sub(r"\s+", " ", s)


def norm_lookup_variants(name: str) -> tuple[str, ...]:
    """Return deduplicated colon-spacing lookup variants around ``normalize_name(name)``."""
    norm = normalize_name(name)
    if not norm:
        return ()
    if ":" not in norm and "：" not in norm:
        return (norm,)
    spaced_colon = _COLON_NON_URL_RE.sub(": ", norm).strip()
    spaced_around_colon = _COLON_NON_URL_RE.sub(" : ", norm).strip()
    tight_colon = _COLON_NON_URL_RE.sub(":", norm).strip()
    fullwidth_tight = _COLON_NON_URL_RE.sub("：", norm).strip()
    fullwidth_spaced = _COLON_NON_URL_RE.sub(" ： ", norm).strip()
    out: list[str] = []
    for cand in (norm, spaced_colon, spaced_around_colon, tight_colon, fullwidth_tight, fullwidth_spaced):
        cleaned = re.sub(r"\s+", " ", cand)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return tuple(out)


class Entity(BaseModel):
    id: str = Field(default_factory=lambda: new_id("ent"))
    type: str  # EntityType.value 이거나, provisional 인 경우 자유 문자열
    name: str
    aliases: list[str] = Field(default_factory=list)
    props: dict[str, Any] = Field(default_factory=dict)
    observations: list[str] = Field(default_factory=list)  # 자료에서 누적된 관찰/주장
    sources: list[str] = Field(default_factory=list)  # document id 들
    provisional: bool = False  # type 이 시드 enum 밖이면 True
    worldview: str | None = None  # 'real' | 'fictional'; None = not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U2, U3)
    created_at: float = Field(default_factory=_now)
    updated_at: float = Field(default_factory=_now)

    @property
    def norm_name(self) -> str:
        return normalize_name(self.name)

    @property
    def slug(self) -> str:
        return slugify(self.name) or self.id

    def is_known_type(self) -> bool:
        return self.type in {t.value for t in EntityType}


class Relation(BaseModel):
    id: str = Field(default_factory=lambda: new_id("rel"))
    type: str  # RelationType.value 이거나 provisional 자유 문자열
    source_id: str
    target_id: str
    props: dict[str, Any] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    provisional: bool = False
    worldview: str | None = None  # 'real' | 'fictional'; None = not judged. The stored value is the summary of the active propositions of the triple (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 6).
    created_at: float = Field(default_factory=_now)

    def is_known_type(self) -> bool:
        return self.type in {t.value for t in RelationType}


class SourceAttachment(BaseModel):
    """Fetcher에서 원문 저장 계층까지 전달하는 비영속 바이너리 아티팩트."""

    kind: Literal["presentation_pdf"]
    source_url: str = Field(repr=False)
    canonical_url: str
    filename: str
    media_type: str
    byte_length: int
    content_sha256: str
    content: bytes = Field(exclude=True, repr=False)
    required: bool = True


class Document(BaseModel):
    """fetcher 가 산출하는 정규화된 소스 문서."""

    id: str = Field(default_factory=lambda: new_id("doc"))
    url: str | None = None
    canonical_url: str | None = None
    title: str | None = None
    author: str | None = None
    published_at: str | None = None
    fetched_at: float = Field(default_factory=_now)
    raw_text: str = ""
    source_type: str = "web"  # web | youtube | file | text | redirect | xcom
    content_hash: str = ""
    lang: str | None = None
    partial: bool = False  # 부분 처리(예: x.com oEmbed 제목만)
    meta: dict[str, Any] = Field(default_factory=dict)
    # DB JSON/로그에 바이너리를 직렬화하지 않는다. ingest가 원본 저장 후 meta에 경로만 기록한다.
    attachments: list[SourceAttachment] = Field(default_factory=list, exclude=True)
