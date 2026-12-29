"""중앙 프롬프트 엔진 — 지식그래프 추출, 상세 렌더링, 요약, 리서치, 판정 템플릿.

모든 LLM Provider(Gemini 등)가 공유하는 표준 프롬프트 템플릿과 문어체/서술체 어조 규칙을 단일 모듈에서 중앙 관리한다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ..ontology.base import Document
    from .provider import MergeCandidate, RelationCandidate, WorldviewJudgementRequest

Worldview = Literal["real", "fictional"]
_WORLDVIEWS: tuple[Worldview, ...] = ("real", "fictional")


def _validate_worldview(worldview: str) -> Worldview:
    if worldview not in _WORLDVIEWS:
        raise ValueError(f"invalid worldview: {worldview!r}")
    return worldview  # type: ignore[return-value]


# 추출 프롬프트 버전. _SYS 또는 핵심 추출 지침을 바꾸면 올린다.
# v4: summary/observations/key_claims 및 주요 서술 출력에 문어체(서술체: ~한다/~이다/~함) 적용.
# v5: summary 평문(plain text) 작성 규칙 명시 (AsciiDoc/마크다운 마크업 금지).
# v6: 테이블 및 매트릭스 데이터 누락 방지 및 본문 글자 수 계산 제외 규칙 적용.
# v7: 복합 문서의 자막·Presentation 구성요소별 최소 예산 보장.
# v8: executive summary 지침 강화 (단순 서문/도입부 요약 및 메타 소개문 금지, 본문 전체 핵심 실체·결론 압축).
# v9: summary의 한국어 이름을 초록으로 바꿈 (owner, 2026-11-25).
# v10: worldview-parameterized extraction, judge, and research prompts (Phase 1 worldview isolation).
# v11: optional inert <reference_layer_lexicon> block for read-only cross-layer Mention/identity grounding.
# v12: per-document worldview_hint ('real' | 'fictional' | 'mixed') classification during extraction.
# v13: 초록(summary)에는 괄호 표현을 쓰지 않고, observations와 key_claims의 설명 괄호는 앞말과 한 칸 띄어 쓴다 (owner, 2026-12-10).
# v14: exclude bibliography/reference lists, acknowledgements/funding notices, author biographies, boilerplate, and raw timestamp/log dumps from extraction and document summary prompts.
# v15: one extraction prompt for a personal knowledge base that extracts real and in-universe knowledge together and judges each unit: `worldview` of each entity and relation, `observations` (real) and `fictional_observations`. No `worldview_hint` and no fictional prompt variant (docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
# v16: clarify referential/diegetic worldview framing (real-world assertions/claims/hypotheses/reports/metadata vs in-universe narrative statements) and illustrative placeholders (Alice & Bob, synthetic architecture examples -> real).
# v17: add explicit relation selection rules for authored_by, part_of, member_of, and appears_in to prevent domain/range and disjointness conflicts.
# v18: set a 500-character maximum length (250-400 characters recommended) for the document abstract (summary) and align summarize_document_prompt to 1-3 factual sentences.
# v19: enforce initialisms-only consistency and tiered proper-noun/acronym control (with parenthesis-free Korean role phrases for essential unfamiliar initialisms) in document abstracts (summary).
PROMPT_VERSION = "extract-v19"
# 프레젠테이션 저작 프롬프트 버전
PRESENTATION_PROMPT_VERSION = "pres-v2"

# 단일 출처 문서의 LLM 투입 예산 (수집 상한인 20,000자에 맞춤). 병합 문서는 2배 (40,000자).
_SINGLE_DOC_CHAR_BUDGET = 20000
_MERGED_DOC_CHAR_BUDGET = _SINGLE_DOC_CHAR_BUDGET * 2
# render_detail 재시도 하한선(docs/implementation/EXPANSION.md §3.3b) — 이보다 짧으면 두 출처를
# 담기엔 명백히 부족하다고 보고 목표 분량을 올려 재시도.
_MERGED_DETAIL_MIN_CHARS = 1000

# 괄호 표기 (owner, 2026-12-10): 초록을 뺀 모든 프롬프트가 같은 규칙을 쓴다. 초록에는 괄호 표현을 쓰지 않는다.
PARENTHESES_RULE_KO = "괄호 표기: 앞말을 설명하거나 보충하는 소괄호는 영문 병기·수치·한국어 부연 구분 없이 문장·제목·목록 어디서나 앞말과 한 칸 띄어 쓴다 (예: '고주파 제어 (high-frequency control)', '512 스텝 (10.24초)', '초기 판본 (2010년 기준 제9판)', '두세 페이지 (운이 좋으면 다섯 페이지)를'). 닫는 괄호 뒤의 조사는 붙여 쓴다 (예: '오도미터 (odometer)는'). 수식·코드·마크업 문법의 괄호와 원문 고유 표기 (예: 'f(x)', 'Poly(A)')는 바꾸지 않는다."
PARENTHESES_RULE_EN = "In Korean text, put one space before an opening parenthesis that explains the preceding word (e.g. '고주파 제어 (high-frequency control)', '512 스텝 (10.24초)'), and attach a particle directly to the closing parenthesis (e.g. '오도미터 (odometer)는'). Leave the parentheses of formulas, code, markup syntax, and source-specific notations (e.g. 'f(x)', 'Poly(A)') as they are."
PARENTHESES_RULE_SHORT_KO = "설명 괄호는 앞말과 한 칸 띄어 쓴다"
PARENTHESES_RULE_SHORT_EN = "one space before an explanatory parenthesis"
# Maximum character length of a document abstract (summary). Matches ARTICLE_SUMMARY_MAX_CHARS in federation_routes.py.
ABSTRACT_MAX_CHARS = 500
ABSTRACT_NO_PARENTHESES_EN = "Do NOT use parenthetical expressions '( )' in the summary. Do not put an original-language term, an abbreviation, an example, or a number in parentheses; write it as a part of the sentence or leave it out."
ABSTRACT_INITIALS_RULE_EN = "For proper nouns and acronyms in the summary, NEVER mix a full name and its initialism in the same summary (for example, do NOT write 'VMware Cloud Foundation' and then 'VCF', or '양자 내성 암호' and then 'PQC'). When a term has an official initialism and stays in the summary, use ONLY the initialism consistently across the summary. Use a bare initialism ONLY when the document title already gives the full name or initialism, or when the initialism is widely known (for example, AI, LLM, API, TLS, RSA, AES, HTTP, SQL, CPU, GPU). If an unfamiliar initialism is essential to the summary and is not in the title, attach a short 1-2 word Korean role phrase directly in prose without parentheses (for example, '암호 자산 목록인 CBOM'). Replace non-core obscure acronyms, secondary component names, and standard IDs with plain Korean descriptive phrases or omit them."

# The worldview rules of a knowledge unit (rules U3 and U4 of docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md). The extraction prompt (`extract-v16`) and the worldview judgement prompt (`worldview-judge-v2`) use the same text. A change here changes both prompts and needs a new version of both.
WORLDVIEW_ENTITY_RULES = (
    '  * "fictional": the thing exists or is asserted only inside a narrative/fictional universe (a character, an invented place, an invented organization, object, technology, or event).\n'
    '  * "real": the thing is asserted about or exists in the real world (established facts, real-world claims, hypotheses, reports, and production/publication metadata, even if unverified or disputed). A real person, place, or organization that a fiction uses is "real". A creative work (a novel, a film, a game) is "real", because the work exists in the real world.\n'
    '  * Technical/academic illustrative placeholders (such as Alice & Bob in cryptography, synthetic architecture examples, or toy examples in documentation/papers) are "real" unless the document is about a fictional narrative work.'
)
WORLDVIEW_RELATION_RULE = '"real" when the statement of the relation is asserted about the real world (established facts, real-world claims, hypotheses, reports, production/publication metadata, or technical/academic illustrative examples, even if unverified or disputed); "fictional" when it is true or asserted only inside a narrative/fictional universe. It does not follow from the worldview of the two entities.'
WORLDVIEW_EXAMPLES = (
    '  * The author and the publication year of a novel are "real" statements: the novel is a "real" entity, and these statements go to its `observations` and to "real" relations.\n'
    '  * A character of the novel is a "fictional" entity.\n'
    '  * "The hero lives in London" is a "fictional" statement about the "real" entity London: it goes to `fictional_observations` of London, and a relation for it is "fictional".\n'
    '  * "Actor A voices character C" is a "real" relation between a "real" entity and a "fictional" entity.'
)
# The version of the worldview judgement prompt (`judge_worldview_prompt`). The judgement gives a worldview to the units of a stored extraction that has none (docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14). The new `extractions` row of a judgement has this `prompt_version`.
WORLDVIEW_JUDGE_PROMPT_VERSION = "worldview-judge-v2"

_SYS = """You extract a knowledge-graph fragment from a single source document for a
personal knowledge base. The document can state real-world knowledge (tools, research, history, people, organizations, works...), in-universe knowledge of a fiction (stories, games, literature, lore, worldbuilding), or both. Extract the two kinds together, and separate them with the worldview fields below.

{ontology}{reference_lexicon_block}

Rules:
- LANGUAGE & STYLE: write `summary`, every `observations` and `fictional_observations` item, and `key_claims` in Korean
  (한국어) using formal/declarative written style (문어체 / 서술체: e.g. '~한다', '~이다', '~함' without conversational honorifics like '~합니다', '~해요'), REGARDLESS of the source document's language. Keep proper nouns, product/tool/model names, org names, character/work/faction/place names, canon terms, and technical terms in their original form — do NOT transliterate (e.g. "OpenSkill", "arXiv", "LLM agent" stay as-is). Entity `name` and `aliases` stay in their canonical original form (usually the original language).
- summary: 1-3 factual sentences in Korean written style (문어체: ~한다/~이다) providing a comprehensive executive summary (초록) in pure plain text ONLY (평문), at most {abstract_max_chars} characters (recommended 250-400 characters).
  * Length: Keep the summary concise and at most {abstract_max_chars} characters total (recommended 250-400 characters).
  * Scope: You MUST summarize the entire document across its core problem or subject, specific technical solution/architecture/mechanisms or events/settings, and key outcomes/conclusions.
  * NO Preface/Prologue: NEVER write an introductory preface (서문/머리말), teaser, or outline of what the document will discuss. Do NOT merely summarize the opening paragraphs, motivation, or background.
  * NO Meta-phrasing: NEVER use introductory meta-phrases such as '이 글은/본 문서는 ~를 다룬다', '~에 대해 소개한다', '~의 배경을 살펴본다', or '~를 설명한다'. Write direct, substantive factual statements of what was built, how it works, what occurs, and what was achieved or established.
  * Plain text ONLY: Do NOT use any AsciiDoc or Markdown markup syntax (e.g. NEVER use headers like '= Title' or '== Section', block markers like '[NOTE]', tables '|===', links 'link:...', lists, bold/italic, or quote formatting).
  * NO parentheses: {abstract_no_parentheses}
  * Initialisms & Proper Nouns: {abstract_initials_rule}
- PARENTHESES (every `observations` and `fictional_observations` item and `key_claims`; not `summary`, and not an entity `name` or `aliases`): {parentheses_rule}
- entities: the key things this document is ABOUT (tools, repos, models, people, orgs, concepts, works, characters, factions, places, items, events...). Do NOT force narrative, game, or literary entities into software or tool types when a person, organization, work, place, or concept type fits better.
  * Cross-lingual & Canonical Aliases: For proper nouns (characters, persons, organizations, tools, concepts) in translated or localized documents (e.g., Korean text of a foreign or multilingual work), populate `aliases` with the standard English/original name, transliteration variants, and canonical full/short names when known from the text or domain context (e.g., extracting `name="마커스"` with `aliases=["Marcus"]`, `name="울리히"` with `aliases=["Ulrich"]`, `name="이니그마"` with `aliases=["Enigma"]`, `name="메디슨 포켓"` with `aliases=["Medicine Pocket"]`, `name="라플라스"` with `aliases=["Laplace", "Laplace Scientific Computing Center", "라플라스 연구 센터"]`).
- WORLDVIEW OF AN ENTITY (`worldview` of each entity, required, "real" or "fictional"): where the thing exists.
{worldview_entity_rules}
  * When a fiction only uses a real thing, the entity is "real" and its in-universe statements go to `fictional_observations`. When the document describes a fictional version of a real thing as a different being (for example a real emperor as a character with invented traits), extract that version as a separate "fictional" entity.
- STATEMENTS OF AN ENTITY: put each statement that is true in the real world in `observations`. Put each statement that is true only in a fiction (an in-universe statement) in `fictional_observations`. Do not put one statement in both lists.
- WORLDVIEW OF A RELATION (`worldview` of each relation, required, "real" or "fictional"): {worldview_relation_rule}
- WORLDVIEW EXAMPLES:
{worldview_examples}
- FICTIONAL CANON GROUNDING: for in-universe statements, extract ONLY what the source document or the canon of the work states. NEVER backfill biographies, historical facts, or attributes from external real-world memory (for example, if a fictional character shares a name with or is modeled on a real historical figure, extract only what the fictional context states).
- TABLES & DATA MATRICES: When the document contains tables, benchmarks, stat blocks, or comparison matrices,
  you MUST NOT omit or ignore the data inside tables. Extract entities (tools, models, benchmarks,
  metrics, datasets, configurations, characters, items, stats, factions, locations, events) and their relationships directly from table rows and columns.
  Ensure accurate attribute/observation capture for each entity mentioned in tables.
- Do NOT create an entity for the publishing platform, source site, wiki host, news aggregator, or
  forum that merely HOSTS or links to this content (e.g. GeekNews, Hacker News, Reddit, Fandom, Namuwiki,
  a Discourse forum, PyTorch Korea, a personal blog). Include such a site ONLY if the
  document is genuinely ABOUT that platform itself.
- NON-BODY & REFERENCE LIST EXCLUSION: Do NOT extract entities, observations, key claims, or relations solely from bibliography/reference lists, acknowledgements/funding notices, author biographies, comment threads, related-article sidebars, navigation/copyright/disclaimer boilerplate, or raw timestamp/log dumps. Extract cited works or authors ONLY when they are substantively discussed in the main body.
- For each entity pick the single best `type` from the list. If truly none fits,
  leave type as your best guess AND set `proposed_type` to a snake_case suggestion.
- relations: typed edges between entities you listed (reference them by exact `name`).
  Use the relation types provided; only set `proposed_type` if none fits.
  * `authored_by`: creator, vendor, developer, or host organization or person of a software product, work, or event (for example, `Tool/Event -> Org`).
  * `part_of`: structural component inside a software suite or system, or sub-unit inside an organization. NEVER use `part_of` for `Person -> Org` (use `member_of`), NEVER use `part_of` for `Character/Person -> CreativeWork` (use `appears_in`), and do NOT pair `part_of` with `authored_by` on the same `(source, target)` pair.
  * `member_of`: person or sub-organization that belongs to an organization (`Person|Org -> Org`).
  * `appears_in`: character, person, item, or element that appears in a creative work or publication (`Thing -> Work`).
- Do NOT invent facts not supported by the document.
- STRICT PROPORTIONALITY & NO HALLUCINATION: Do NOT invent facts, methods, metrics, lore, or claims not directly supported by the document. If the document is brief or lacks detail, keep your summary, key claims, and entity extraction strictly proportional to what is genuinely stated; NEVER extrapolate speculative architectures, unmentioned results or lore, or fabricated facts.
"""


import hashlib
import re

from .same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_TRUE

_LEADING_BIBLIO_LABEL_RE = re.compile(
    r"(?:저자|작성자|발행(?:일자|일)?|출처|원문|URL|DOI|arXiv(?:\s+ID)?|"
    r"Author|Published(?:\s+(?:at|date))?|Source)\s*:",
    re.IGNORECASE,
)
_DOCUMENT_HEADING_RE = re.compile(r"^(?:=|#)\s+\S")
_THEMATIC_BREAK_RE = re.compile(r"^(?:'{3}|-{3,}|\*{3,}|_{3,})$")
_ORIGINAL_LINK_FIELD_RE = re.compile(
    r"^(?:URL|원문(?:\s*(?:URL|링크))?)\s*:", re.IGNORECASE
)
_PAREN_MD_LINK_RE = re.compile(
    r"\s*\(\s*\[[^\]]+\]\(https?://[^)]+\)\s*\)", re.IGNORECASE
)
_PAREN_ADOC_LINK_RE = re.compile(
    r"\s*\(\s*https?://[^\s\[]+\[[^\]]*\]\s*\)", re.IGNORECASE
)
_PAREN_RAW_URL_RE = re.compile(
    r"\s*\(\s*https?://[^\s)]+\s*\)", re.IGNORECASE
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)]+\)", re.IGNORECASE)
_ADOC_LINK_RE = re.compile(r"https?://[^\s\[]+\[([^\]]*)\]", re.IGNORECASE)
_RAW_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def remove_leading_original_link(text: str | None) -> str:
    """상세 본문 선두 서지 행에서 중복 원문 링크만 제거한다.

    문서 제목 직후(또는 제목이 없으면 첫 행)의 서지 메타데이터만 대상으로 한다. 저자·발행일·출처명·세션 ID·DOI 등은 보존하고, UI의 ``원문 열기``와 중복되는 URL/하이퍼링크만 제거한다. 본문 안의 링크와 인용은 변경하지 않는다.
    """
    if not text:
        return ""

    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        return ""

    candidate = first
    if _DOCUMENT_HEADING_RE.match(lines[first].strip()):
        candidate = first + 1
        while candidate < len(lines) and not lines[candidate].strip():
            candidate += 1

    if candidate >= len(lines):
        return sanitize_rendered_detail(text.strip())

    candidate_text = lines[candidate].strip()
    candidate_core = candidate_text.lstrip(">_*` ([")
    if (
        not _LEADING_BIBLIO_LABEL_RE.match(candidate_core)
        or not re.search(r"https?://", candidate_text, re.IGNORECASE)
    ):
        return sanitize_rendered_detail(text.strip())

    prefix = ""
    suffix = ""
    inner = candidate_text
    if inner.startswith("_") and inner.endswith("_") and len(inner) > 1:
        prefix, suffix, inner = "_", "_", inner[1:-1]
    elif inner.startswith("**") and inner.endswith("**") and len(inner) > 3:
        prefix, suffix, inner = "**", "**", inner[2:-2]
    elif inner.startswith(">"):
        prefix, inner = "> ", inner[1:].lstrip()

    cleaned_parts: list[str] = []
    for part in re.split(r"\s+\|\s+", inner):
        if _ORIGINAL_LINK_FIELD_RE.match(part) and re.search(
            r"https?://", part, re.IGNORECASE
        ):
            continue
        part = _PAREN_MD_LINK_RE.sub("", part)
        part = _PAREN_ADOC_LINK_RE.sub("", part)
        part = _MD_LINK_RE.sub(r"\1", part)
        part = _ADOC_LINK_RE.sub(r"\1", part)
        part = _PAREN_RAW_URL_RE.sub("", part)
        part = _RAW_URL_RE.sub("", part)
        part = re.sub(r"\s+", " ", part).strip()
        if part and not re.fullmatch(
            r"(?:URL|원문(?:\s*(?:URL|링크))?)\s*:", part, re.IGNORECASE
        ):
            cleaned_parts.append(part)

    replacement = " | ".join(cleaned_parts)
    if replacement:
        lines[candidate] = f"{prefix}{replacement}{suffix}"
        return sanitize_rendered_detail("\n".join(lines).strip())

    end = candidate + 1
    while end < len(lines) and not lines[end].strip():
        end += 1
    if end < len(lines) and _THEMATIC_BREAK_RE.fullmatch(lines[end].strip()):
        end += 1
        while end < len(lines) and not lines[end].strip():
            end += 1

    kept_prefix = lines[:candidate]
    while kept_prefix and not kept_prefix[-1].strip():
        kept_prefix.pop()
    kept_suffix = lines[end:]
    while kept_suffix and not kept_suffix[0].strip():
        kept_suffix.pop(0)

    if kept_prefix and kept_suffix:
        cleaned = "\n".join(kept_prefix + [""] + kept_suffix).strip()
    else:
        cleaned = "\n".join(kept_prefix + kept_suffix).strip()

    return sanitize_rendered_detail(cleaned)


_ADOC_NON_AUTHOR_LINE_RE = re.compile(
    r"^(?::[a-zA-Z0-9_-]+:|={1,6}\s+|#{1,6}\s+|\[|'''|---|//|\.|\*|-|_|\|)"
)


def sanitize_rendered_detail(text: str | None, format: str = "adoc") -> str:
    """상세 본문에서 중복 원문 링크, AsciiDoc 저자 라인 및 미디어 플랫폼 인용 오염을 정제한다."""
    if not text:
        return ""

    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is not None and lines[first].strip().startswith("= "):
        # AsciiDoc 표준: 저자 라인은 = 문서제목 바로 다음 행(first + 1)에 빈 줄 없이 위치함
        if first + 1 < len(lines):
            line = lines[first + 1].strip()
            if line and not _ADOC_NON_AUTHOR_LINE_RE.match(line):
                lines.pop(first + 1)
                while first + 1 < len(lines) and not lines[first + 1].strip():
                    lines.pop(first + 1)
                text = "\n".join(lines).strip()

    # 단순 비디오 채널/호스팅 플랫폼 quote 인용 소각 ([quote, Orbrium...] -> [quote])
    cleaned = re.sub(
        r"\[quote,\s*(?:Orbrium|유튜브|YouTube|채널|업로더)[^\]]*\]",
        "[quote]",
        text,
        flags=re.IGNORECASE,
    )
    return cleaned

_ADOC_CORRUPTED_PATTERNS = (
    r"(?:^|\n)={1,5}\s+",
    r"(?:^|\n)#{1,6}\s+",
    r"(?:^|\n)\[(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION|quote|source|cols|caption|#)[^\]]*\]",
    r"(?:^|\n)\[\[[^\]]+\]\]",
    r"<<[^>]+>>",
    r"xref:[^\[]+\[[^\]]*\]",
    r"(?:^|\n)\|===",
    r"(?:^|\n):[a-zA-Z0-9_-]+:",
    r"(?:^|\n)(?:include|image|link)::",
    r"link:https?://",
    r"(?:^|\n)(?:_{4,}|={4,}|-{4,}|\.{4,}|`{3,})",
)


def is_corrupted_summary(text: str | None) -> bool:
    """텍스트에 AsciiDoc 또는 마크다운 구조/블록/속성 마크업이 잔존하는지 판정."""
    if not text:
        return False
    s = text.strip()
    return any(re.search(pat, s, re.MULTILINE | re.IGNORECASE) for pat in _ADOC_CORRUPTED_PATTERNS)


_PREFACE_SUMMARY_PATTERNS = (
    re.compile(
        r"^(?:(?:이|본)\s*(?:글|문서|논문|자료|포스트|아티클|기사)(?:[은는]|에서는|에서)?|본고에서는)\s+.*?(?:다룬다|소개한다|살펴본다|알아본다|설명한다|안내한다|정리한다|공유한다|공유하고자\s*한다|소개하고자\s*한다|설명하고자\s*한다)\.?$",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(
        r"^(?:(?:이|본)\s*(?:글|문서|논문|자료|포스트|아티클|기사)(?:[은는]|에서는|에서)?|본고에서는)\s+.*?(?:다룬다|소개한다|살펴본다|알아본다|설명한다|안내한다|정리한다|공유한다|공유하고자\s*한다|소개하고자\s*한다|설명하고자\s*한다)\.",
        re.IGNORECASE,
    ),
    re.compile(
        r".*?(?:에\s*대해\s*(?:차례로\s*)?(?:살펴본다|알아본다|소개한다|설명한다)|의\s*개요와\s*배경을\s*다룬다)\.?$",
        re.DOTALL | re.IGNORECASE,
    ),
)


def is_preface_summary(text: str | None) -> bool:
    """텍스트가 본문 전체 요약이 아닌 도입부/서문 메타 안내문인지 판정."""
    if not text:
        return False
    s = text.strip()
    return any(pat.search(s) for pat in _PREFACE_SUMMARY_PATTERNS)


def clean_plain_summary(text: str | None) -> str:
    """요약 텍스트 또는 상세 본문(detail/raw_text)에서 모든 AsciiDoc/마크다운 마크업을 제거하고 순수 평문 추출."""
    if not text:
        return ""
    s = text.strip()
    if not s:
        return ""

    lines = s.splitlines()
    cleaned_paragraphs: list[list[str]] = []
    current_p: list[str] = []
    extracted_title: str | None = None

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            if current_p:
                cleaned_paragraphs.append(current_p)
                current_p = []
            continue

        # 1. 문서 제목 헤더 추출 (= Title 또는 # Title)
        h_m = re.match(r"^(?:={1,5}|#{1,6})\s+(.+)$", line)
        if h_m:
            if not extracted_title:
                extracted_title = h_m.group(1).strip()
            # 제목 라인은 본문 단락에서 제외
            continue

        # 2. 문서 속성 (:key: value, :toc:, :toc-title: 등) 스킵
        if re.match(r"^:[a-zA-Z0-9_-]+:\s*.*$", line):
            continue

        # 3. 서지 정보 및 메타데이터 헤더 스킵 (예: _저자: ... | 발행일: ... | 출처: ..._ / > 저자: ... / 저자: ...)
        unwrapped = re.sub(r"^>+\s*", "", line).strip("_*` \t")
        if re.match(
            r"^(?:저자|작성자|글쓴이|Author(?:s)?|발행(?:일|일자)?|게시일|날짜|Date|Published|출처|Source|DOI|arXiv(?: ID)?|URL|Link|카테고리|Category|분류)\s*:",
            unwrapped,
            re.IGNORECASE,
        ) or (
            "|" in unwrapped
            and re.search(
                r"(?:저자|작성자|글쓴이|Author|발행|게시일|날짜|Date|Published|출처|Source|DOI|arXiv)\s*:",
                unwrapped,
                re.IGNORECASE,
            )
        ):
            continue

        # 4. 블록 레이블/메타데이터 ([quote...], [NOTE], [source...], [cols...], [#anchor], [[anchor]] 등) 스킵
        if re.match(r"^\[(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION|quote|source|cols|caption|#)[^\]]*\]$", line, re.IGNORECASE) or re.match(r"^\[\[[^\]]*\]\]$", line):
            continue

        # 5. 블록 구분선 (____, ====, ----, ...., |===, ```, ''', ***) 스킵
        if re.match(r"^(?:\|===|_{3,}|={3,}|-{3,}|\.{3,}|`{3,}|\*{3,}|'{3,})\s*$", line):
            continue

        # 6. 인라인 콜아웃 라인 (<1> 설명) 스킵
        if re.match(r"^<\d+>\s*.*$", line):
            continue

        # 7. 테이블 행 (| col1 | col2) 스킵
        if line.startswith("|"):
            continue

        # 8. 이미지/매크로 (image::url[...], include::...) 스킵
        if re.match(r"^(?:image|include)::[^\[]*\[.*\]$", line, re.IGNORECASE):
            continue

        # 9. 인라인 서식 제거
        # 인라인 코드: `text` -> text
        line = re.sub(r"`([^`\n]+)`", r"\1", line)
        # 형광/하이라이트: #text# or ==text== -> text
        line = re.sub(r"(?<!#)#(?![\s#])([^#\n]+?)(?<![\s#])#(?!#)", r"\1", line)
        line = re.sub(r"(?<!=)==(?!=)([^=\n]+?)(?<!=)==(?!=)", r"\1", line)
        # 굵게: **text** or *text* -> text
        line = re.sub(r"(?<!\*)\*\*(?!\*)([^*\n]+?)(?<!\*)\*\*(?!\*)", r"\1", line)
        line = re.sub(r"(?<!\*)\*(?![\s\*])([^*\n]+?)(?<![\s\*])\*(?!\*)", r"\1", line)
        # 기울임: _text_ -> text
        line = re.sub(r"(?<!_)_(?![\s_])([^_\n]+?)(?<![\s_])_(?!_)", r"\1", line)
        # 상호참조/앵커: <<anchor, label>> -> label / xref:anchor[label] -> label / [[anchor]] -> 제거
        line = re.sub(r"&lt;&lt;(?:[^,>]+,\s*)?([^&>]+)&gt;&gt;", r"\1", line)
        line = re.sub(r"<<(?:[^,>]+,\s*)?([^>]+)>>", r"\1", line)
        line = re.sub(r"xref:[^\[]+\[(.*?)\]", r"\1", line)
        line = re.sub(r"\[\[[^\]]+\]\]", "", line)
        line = re.sub(r"\[#[^\]]+\]", "", line)
        # 링크: link:https://url[text] -> text / https://url[text] -> text
        line = re.sub(r"link:https?://[^\s\[\]]+\[(.*?)\]", r"\1", line)
        line = re.sub(r"https?://[^\s\[\]]+\[(.*?)\]", r"\1", line)
        # 콜아웃: // <1> or <1>
        line = re.sub(r"//\s*<\d+>", "", line)
        line = re.sub(r"<\d+>", "", line)
        # 인라인 블록 태그 및 구분자 잔여물 ([NOTE], |===, ____ 등) 제거
        line = re.sub(r"\[(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION|quote|source|cols|caption|#)[^\]]*\]", "", line, flags=re.IGNORECASE)
        line = re.sub(r"\|={2,}", "", line)
        line = re.sub(r"_{3,}|={3,}|-{3,}|\.{3,}|`{3,}|\*{3,}|'{3,}", "", line)
        # 인용 및 리스트 기호 (> quote, * item, - item) 제거
        line = re.sub(r"^>+\s*", "", line)
        line = re.sub(r"^[*-]\s+", "", line)
        line = re.sub(r"\s+", " ", line)

        line = line.strip()
        if line:
            current_p.append(line)

    if current_p:
        cleaned_paragraphs.append(current_p)

    # 본문 단락 중 가장 의미 있는 서술 단락 선택 (서문/메타 소개 단락 우선 회피)
    for p_lines in cleaned_paragraphs:
        p_text = " ".join(p_lines).strip()
        if len(p_text) >= 20 and not is_preface_summary(p_text):
            return p_text

    # 적절한 비(非)서문 단락이 없으면 20자 이상 단락, 그 다음 첫 번째 단락 순서로 폴백
    for p_lines in cleaned_paragraphs:
        p_text = " ".join(p_lines).strip()
        if len(p_text) >= 20:
            return p_text

    if cleaned_paragraphs:
        p_text = " ".join(cleaned_paragraphs[0]).strip()
        if p_text:
            return p_text

    # 만약 본문 단락이 전혀 없지만 제목이 있었다면 제목 기반 요약 반환
    if extracted_title:
        extracted_title = clean_plain_summary(extracted_title)
        if extracted_title:
            return f"{extracted_title}에 관한 자료이다."

    return ""


from .table_budget import split_text_segments, slice_text, slice_text_with_table_exemption
from .untrusted import UNTRUSTED_DATA_WARNING, content_nonce, frame_untrusted_data, frame_untrusted_source


def _budgeted_length(text: str, strategy: str) -> int:
    if strategy == "strict":
        return len(text)
    return sum(
        len(segment.content)
        for segment in split_text_segments(text)
        if not segment.is_table
    )


def _slice_component_content(
    text: str,
    components: list[dict],
    limit: int,
    *,
    strategy: str,
) -> str:
    """복합 원문의 주요 구성요소에 예산을 먼저 배정한 뒤 원래 순서로 조립한다."""
    if limit <= 0 or not text:
        return text

    spans: list[tuple[int, int, dict]] = []
    last_end = 0
    for raw in components:
        if not isinstance(raw, dict):
            return slice_text(text, limit, strategy=strategy)
        try:
            start = int(raw.get("start"))
            end = int(raw.get("end"))
        except (TypeError, ValueError):
            return slice_text(text, limit, strategy=strategy)
        if start < last_end or start < 0 or end <= start or end > len(text):
            return slice_text(text, limit, strategy=strategy)
        spans.append((start, end, raw))
        last_end = end
    if len(spans) < 2:
        return slice_text(text, limit, strategy=strategy)

    component_costs = [
        _budgeted_length(text[start:end], strategy) for start, end, _ in spans
    ]
    reserve = max(1, limit // max(3, len(spans)))
    allocations = [min(cost, reserve) for cost in component_costs]
    remaining = max(0, limit - sum(allocations))

    # 짧은 구성요소의 잔여분부터 완전히 채운 뒤 긴 구성요소에 남은 예산을 준다.
    for index in sorted(
        range(len(spans)),
        key=lambda i: (component_costs[i] - allocations[i], i),
    ):
        need = component_costs[index] - allocations[index]
        if need <= 0 or remaining <= 0:
            continue
        extra = min(need, remaining)
        allocations[index] += extra
        remaining -= extra

    output: list[str] = []
    cursor = 0
    for index, (start, end, _raw) in enumerate(spans):
        if start > cursor and remaining > 0:
            context = text[cursor:start]
            context_cost = _budgeted_length(context, strategy)
            context_budget = min(context_cost, remaining)
            if context_budget:
                output.append(slice_text(context, context_budget, strategy=strategy))
                remaining -= context_budget
        output.append(
            slice_text(text[start:end], allocations[index], strategy=strategy)
        )
        cursor = end
    if cursor < len(text) and remaining > 0:
        output.append(slice_text(text[cursor:], remaining, strategy=strategy))
    return "\n\n".join(part.strip() for part in output if part.strip())


def _reference_lexicon_block(reference_lexicon: str | None) -> str:
    cleaned = (reference_lexicon or "").strip()
    if not cleaned:
        return ""
    safe_lexicon = re.sub(r"<(\s*/?\s*reference_layer_lexicon)\b", r"&lt;\1", cleaned, flags=re.IGNORECASE)
    return (
        "\n\n<reference_layer_lexicon>\n"
        "INERT READ-ONLY REFERENCE LAYER LEXICON (never copy claims, lore, or observations from this block into summary, observations, key_claims, or intra-KB relations).\n"
        "Use these entries ONLY to normalize entity names/aliases and emit `bridge_targets` (`bridge_kind`, `target_theme_number`, `target_entity_id`) as read-only Mention/identity links when the source document explicitly discusses that entity:\n"
        "- Allowed `bridge_kind` values: `about_work`, `discusses_fictional`, `based_on_real`, `same_subject_cross_layer`, `canon_variant_of`.\n"
        "- NEVER copy reference lore, plot, or external observations into `summary`, `observations`, `key_claims`, or intra-KB `relations`.\n"
        "- SKIP disjoint TBox homonyms (for example, do NOT link a real-world `Org` to a fictional `Person`).\n"
        f"{safe_lexicon}\n"
        "</reference_layer_lexicon>"
    )


def extract_system_prompt(ontology_block: str, *, reference_lexicon: str = "") -> str:
    """Return the system prompt of the structured extraction. One prompt serves each personal knowledge base: the model judges the worldview of each unit (`extract-v15`)."""
    return _SYS.format(
        ontology=ontology_block,
        reference_lexicon_block=_reference_lexicon_block(reference_lexicon),
        abstract_max_chars=ABSTRACT_MAX_CHARS,
        abstract_no_parentheses=ABSTRACT_NO_PARENTHESES_EN,
        abstract_initials_rule=ABSTRACT_INITIALS_RULE_EN,
        parentheses_rule=PARENTHESES_RULE_EN,
        worldview_entity_rules=WORLDVIEW_ENTITY_RULES,
        worldview_relation_rule=WORLDVIEW_RELATION_RULE,
        worldview_examples=WORLDVIEW_EXAMPLES,
    )


def doc_to_prompt(doc: Document, *, full_content: bool = False) -> str:
    """Document -> LLM 프롬프트 본문.

    단일 출처 및 병합 문서의 텍스트 투입 한도를 get_settings()에서 동적으로 결정. full_content=True 또는 doc.meta['full_content']=True 인 경우 글자 수 상한 슬라이싱을 건너뛰고 Safety Cap(기본 100,000자) 한도 내에서 전문을 온전히 보존. 테이블(Markdown/AsciiDoc/HTML 표) 내 문자는 슬라이싱 전략(기본 table-exemption)에 따라 보존.

    The text (title, URL, source type, and content) is untrusted: it is inside the ``untrusted_source_document`` frame of the agent path (``untrusted.frame_untrusted_source``), with a nonce that the text gives (``untrusted.content_nonce``), so the same document gives the same prompt.
    """
    return _frame_document_text(doc, _document_text(doc, full_content=full_content))


def _frame_document_text(doc: Document, text: str) -> str:
    """Frame the prompt text of one document as untrusted source data."""
    sha256 = hashlib.sha256((doc.raw_text or "").encode("utf-8")).hexdigest()
    _nonce, _warning, framed = frame_untrusted_source(raw_text=text, document_id=doc.id, sha256=sha256, nonce=content_nonce(doc.id, sha256, text))
    return framed


def _document_text(doc: Document, *, full_content: bool = False) -> str:
    """The prompt text of one document before the frame: the head lines, then ``CONTENT:`` and the sliced text."""
    head = []
    if doc.title:
        head.append(f"TITLE: {doc.title}")
    if doc.url:
        head.append(f"URL: {doc.url}")
    head.append(f"SOURCE_TYPE: {doc.source_type}")
    from ..core.config import get_settings
    settings = get_settings()
    is_full = full_content or bool((doc.meta or {}).get("full_content"))
    if is_full:
        limit = max(100000, settings.pdf_max_extract_chars * 2)
    elif (doc.meta or {}).get("extra_sources"):
        limit = settings.effective_merged_extract_char_budget
    elif doc.source_type in ("pdf", "odt"):
        limit = settings.pdf_max_extract_chars
    else:
        limit = settings.extract_char_budget
    components = (doc.meta or {}).get("content_components") or []
    if isinstance(components, list) and len(components) >= 2:
        content_body = _slice_component_content(
            doc.raw_text or "",
            components,
            limit,
            strategy=settings.slicing_strategy,
        )
    else:
        content_body = slice_text(
            doc.raw_text or "", limit, strategy=settings.slicing_strategy
        )
    return "\n".join(head) + "\n\nCONTENT:\n" + content_body


def extract_fallback_prompt(sys: str, body: str) -> str:
    """스키마 강제 실패 시 JSON 직접 파싱을 유도하는 폴백 프롬프트."""
    return (
        sys
        + "\n\nReturn ONLY valid JSON matching this shape:\n"
        + '{"summary":str,"key_claims":[str],'
        '"entities":[{"name":str,"type":str,"worldview":"real"|"fictional","aliases":[str],'
        '"observations":[str],"fictional_observations":[str],"proposed_type":str|null}],'
        '"relations":[{"source":str,"target":str,"type":str,"worldview":"real"|"fictional","proposed_type":str|null}]}'
        + f"\n(Note: 'summary' must be 1-3 factual plain text sentences in Korean written style, at most {ABSTRACT_MAX_CHARS} characters (recommended 250-400 characters), providing an executive summary across the entire document without writing an introductory preface, teaser, markup, or parentheses)\n"
        + f"(Summary initialisms & proper nouns: {ABSTRACT_INITIALS_RULE_EN})\n"
        + "\n\nDOCUMENT:\n"
        + body
    )


def summarize_document_prompt(doc: Document) -> str:
    """Build a prompt that generates a concise Korean plain-text executive summary for a document."""
    body = doc_to_prompt(doc)
    return (
        f"Summarize the entire document below into a cohesive 1 to 3 sentence factual executive summary in Korean (한국어) written style (문어체: ~한다/~이다, no conversational honorifics), at most {ABSTRACT_MAX_CHARS} characters (recommended 250-400 characters). "
        "Summarize ONLY the main substantive content and ignore bibliography/reference lists, acknowledgements/funding notices, author biographies, boilerplate, and raw appendix dumps. "
        "Keep proper nouns, product names, and technical terms in their original form without transliteration. "
        "Output ONLY pure plain text without Markdown, AsciiDoc, prefaces, or bullet lists. "
        f"{ABSTRACT_NO_PARENTHESES_EN} {ABSTRACT_INITIALS_RULE_EN}\n\n"
        f"{body}\n\nSUMMARY:"
    )


def condense_summary_prompt(summary: str, *, max_chars: int = ABSTRACT_MAX_CHARS) -> str:
    """Build a prompt that condenses an overlong Korean abstract to at most max_chars plain-text characters."""
    limit = max(1, int(max_chars))
    text = (summary or "").strip()
    nonce = content_nonce(text)
    target_note = " (recommended 250-400 characters)" if limit >= 400 else ""
    return (
        f"Condense the Korean document abstract below into 1 to 3 factual sentences of at most {limit} characters{target_note}. "
        "Preserve all core facts (subject or problem, key solution/mechanism or events, and main outcomes/conclusions) without adding or inventing new facts. "
        "Write in Korean (한국어) written style (문어체: ~한다/~이다, no conversational honorifics). "
        "Keep proper nouns, product/tool names, and technical terms in their original form without transliteration. "
        "Output ONLY pure plain text without AsciiDoc, Markdown, prefaces, meta-phrasing, or bullet lists. "
        f"{ABSTRACT_NO_PARENTHESES_EN} {ABSTRACT_INITIALS_RULE_EN}\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"ORIGINAL_SUMMARY:\n{frame_untrusted_data(text, label='summary', nonce=nonce)}\n\n"
        "CONDENSED_SUMMARY:"
    )


# The mark of a `fictional` unit in the question-answering context of a personal knowledge base (``retrieval.query._build_context``, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12).
FICTION_MARK = "[fiction]"


def summarize_search_prompt(query: str, context: str, *, worldview: Worldview | None) -> str:
    """검색된 컨텍스트만 사용해 질의에 답하는 프롬프트(인용 포함, 환각 억제, 문어체).

    ``worldview`` is the knowledge type of a shared knowledge base. ``None`` is the context of a personal knowledge base: it marks each fictional unit with ``FICTION_MARK``, and the prompt tells the model that a marked statement is true only inside a fiction (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12).
    """
    if worldview is None:
        wv_rule = (
            f"A line or statement of the context that starts with {FICTION_MARK} is true only inside a fiction, not in the real world. "
            "Do not present a marked statement as a real-world fact, and say that it is fiction when you use it. "
            "Do not mix fictional and real facts. "
        )
    elif _validate_worldview(worldview) == "fictional":
        wv_rule = (
            "Treat all entities and claims strictly within the fictional canon described in the context; "
            "do not import external real-world biographies or history unless explicitly stated in the context. "
        )
    else:
        wv_rule = ""
    # The context is text of the knowledge base, which comes from ingested documents.
    nonce = content_nonce(query, context)
    return (
        "You answer the user's query using ONLY the knowledge-base context below. "
        "Do not invent facts beyond it. Cite entities in [brackets]. "
        f"{wv_rule}"
        "If the context is insufficient, say so plainly. "
        "Write the answer in Korean (한국어) using objective written style (문어체: ~한다/~이다, "
        "do not use conversational honorifics like ~합니다/~해요), but keep proper nouns, "
        "product/tool names, and technical terms in their original form (do not transliterate). "
        "Write in pure plain text without any AsciiDoc or Markdown markup syntax. "
        f"{PARENTHESES_RULE_EN} "
        "Be concise.\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"QUERY: {query}\n\nCONTEXT:\n{frame_untrusted_data(context, label='context', nonce=nonce)}\n\nANSWER:"
    )


def images_block(images: list[dict]) -> str:
    """render_detail 프롬프트에 삽입할 후보 이미지 큐레이션 지시 블록."""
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
        "인물·프로필 사진, 로고·아이콘, 테이블(표) 내부에 삽입되어 있던 부속 아이콘/미디어, "
        "본문 이해와 무관하거나 그저 '예쁜' 이미지. **애매하면 "
        "넣지 마라.** 필요한 설명적 그림이 하나도 없으면 한 장도 넣지 않는다(그게 정상이다).\n"
        f"{listing}\n"
    )


def images_block_adoc(images: list[dict]) -> str:
    """The image candidates block of the body prompt (``rendition_templates``)."""
    if not images:
        return ""
    listing = "\n".join(
        f"[{i}] url: {('/image?p=' + im['local']) if im.get('local') else im.get('url', '')}\n"
        f"    alt: {im.get('alt', '') or '(없음)'}"
        + (f"\n    caption: {im['caption']}" if im.get("caption") else "")
        for i, im in enumerate(images)
    )
    # The URLs, alt texts, and captions come from the source document.
    nonce = content_nonce(listing)
    return (
        "\n[원문에서 수집한 이미지 후보]\n"
        "원칙: **내용 이해에 꼭 필요한 그림만** 넣는다. 구조도·아키텍처 다이어그램, 데이터 차트/그래프, "
        "알고리즘·플로우 도식, 핵심 스크린샷 같은 **설명적 그림**만 허용한다. 관련 내용 바로 옆에 "
        'AsciiDoc `image::url[alt 설명, title="캡션"]` 형태로 넣되 url 은 목록 값을 한 글자도 바꾸지 말고 그대로, '
        "alt 와 title 캡션은 한국어 (문어체 서술)로 달아라.\n"
        "다음은 절대 넣지 마라: 대표/히어로/썸네일/소셜카드 이미지, 장식·분위기 사진, 인물·프로필 사진, "
        "로고·아이콘, 테이블 (표) 내부에 삽입되어 있던 부속 아이콘/미디어, 본문 이해와 무관하거나 그저 '예쁜' 이미지. **애매하면 넣지 마라.** 필요한 설명적 그림이 하나도 없으면 넣지 않는다.\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n"
        f"{frame_untrusted_data(listing, label='image_candidates', nonce=nonce)}\n"
    )


def build_extraction_prompt_bundle(
    ontology_block: str,
    *,
    template: str,
    images: list[dict] | None = None,
    merged: bool = False,
    scale: int = 1,
    focus: str | None = None,
    reference_lexicon: str = "",
) -> dict[str, str]:
    """Return the canonical extraction and body prompt bundle for server and client extractors. ``template`` is a rendition template identifier (``rendition_templates``); there is no default template."""
    from .rendition_templates import rendition_template

    chosen = rendition_template(template)
    return {
        "template": chosen.id,
        "template_version": chosen.version,
        "prompt_version": PROMPT_VERSION,
        "extract_system_prompt": extract_system_prompt(ontology_block, reference_lexicon=reference_lexicon),
        "render_detail_prompt": chosen.build_instructions(images=images, merged=merged, scale=scale, focus=focus),
    }


def render_detail_prompt(
    body: str,
    images: list[dict],
    *,
    merged: bool,
    template: str,
    scale: int = 1,
    focus: str | None = None,
) -> str:
    """The body prompt of one rendition template with the source text (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.2). The rules are in ``rendition_templates``; this module keeps no copy of them."""
    from .rendition_templates import render_prompt

    return render_prompt(template, body, images, merged=merged, scale=scale, focus=focus)


def compose_presentation_prompt_adoc(
    title: str,
    detail: str,
    summary: str | None = None,
    *,
    author: str | None = None,
    published_at: str | None = None,
    focus: str | None = None,
    slide_budget: int = 10,
    theme: str = "night",
    transition: str = "slide",
    images: list[dict] | None = None,
) -> str:
    """원문 기술 지식을 바탕으로 전문 테크니컬 발표 슬라이드와 발표자 노트를 집필하는 프롬프트.

    Presenti.ai 가이드라인을 반영:
    1. One Slide, One Message & 결론형 제목 작성 (단순 요약 불릿 열거 금지)
    2. 헤드라인 + 시각 자료 (이미지/다이어그램/표/콜아웃) + 근거 & 하이라이트 레이아웃
    3. 3초 내 인지를 위한 AsciiDoc 하이라이트 (#키워드#) 적극 적용
    4. 본문 시각 자료 (이미지) 활용
    5. 16:9 와이드스크린 표준 비율 규격
    """
    focus_section = (
        f"\n[★ 최우선 중점 발표 초점 (Focus)]\n"
        f"- 이번 발표에서는 다음 주제 및 관점을 가장 비중 있게 다루어라: **{focus.strip()}**\n"
        f"- 해당 주제에 대해 원문의 기술적 세부사항과 작동 원리를 심도 있게 풀어내라.\n\n"
        if focus and focus.strip()
        else ""
    )

    # The title, the author, the date, and the summary come from the source document. A line break in them cannot make a new line of the prompt.
    title_line = " ".join(str(title).split())
    author_line = f":author: {' '.join(author.split())}\n" if author and author.strip() else ""
    date_line = f":revdate: {' '.join(published_at.split())}\n" if published_at and published_at.strip() else ""

    min_slides = max(4, slide_budget - 2)
    max_slides = slide_budget + 4

    # Extract available images from metadata and detail text
    extracted_images: list[dict] = []
    seen_srcs = set()
    if images:
        for img in images:
            if isinstance(img, dict):
                src = img.get("local") or img.get("url")
                if src and src not in seen_srcs:
                    seen_srcs.add(src)
                    extracted_images.append({
                        "src": src,
                        "alt": img.get("alt") or img.get("caption") or "본문 설명 이미지",
                    })

    for m in re.finditer(r"image::?([^\[\s]+)\[(.*?)\]", detail):
        src = m.group(1).strip()
        alt = m.group(2).strip() or "본문 구조도/이미지"
        if src and src not in seen_srcs:
            seen_srcs.add(src)
            extracted_images.append({"src": src, "alt": alt})

    meta_lines = [f"- 문서 제목: {title_line}"]
    if author_line:
        meta_lines.append(f"- {author_line.strip()}")
    if date_line:
        meta_lines.append(f"- {date_line.strip()}")
    meta_lines.append(f"- 초록: {summary or '(없음)'}")
    metadata_text = "\n".join(meta_lines)
    image_listing = "\n".join(f"- 이미지 {idx}: `image::{item['src']}[{item['alt']}]`" for idx, item in enumerate(extracted_images[:6], 1))
    nonce = content_nonce(metadata_text, image_listing)
    if extracted_images:
        img_lines = ["\n[★ 본문에 포함된 시각 자료 (이미지) 목록 - 장표에 적극 배치 필수]"]
        img_lines.append("원문에 아래 시각 자료들이 포함되어 있다. 설명글만 나열하지 말고, 핵심 아키텍처/비교/설명 장표에 `image::{경로}[{설명}, 600, align=\"center\"]` 문법으로 적절히 배치하라:")
        img_lines.append(frame_untrusted_data(image_listing, label="image_list", nonce=nonce))
        img_lines.append("")
        images_section = "\n".join(img_lines)
    else:
        images_section = (
            "\n[★ 시각 자료 및 이미지 활용 안내]\n"
            "- 원문에 아키텍처 다이어그램, 도식, 캡처 등 이미지 링크 (`image::...[]`)가 있다면 반드시 슬라이드에 포함하라.\n"
            "- 이미지가 없는 경우 단순 텍스트 나열을 피하고 비교 표 (`|===`), 인용구 (`[quote]`), 핵심 콜아웃 (`[NOTE]`, `[TIP]`, `[IMPORTANT]`)을 적극 배치하여 시각적 설득력을 극대화하라.\n\n"
        )

    return (
        "당신은 세계 최고의 기술 컨퍼런스 (QCon, Strange Loop, AWS re:Invent)의 수석 테크니컬 스피커이자 프레젠테이션 디자이너다.\n"
        "제공된 기술 문서 (AsciiDoc)의 핵심 통찰을 바탕으로, 청중을 사로잡을 **Asciidoctor reveal.js 전용 프레젠테이션 슬라이드 덱**을 직접 집필하라.\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"[원문 정보]\n"
        f"{frame_untrusted_data(metadata_text, label='document_metadata', nonce=nonce)}\n"
        f"{focus_section}"
        f"{images_section}"
        "[★ 프레젠테이션 저작 핵심 원칙 (Presenti.ai 가이드라인 반영)]\n\n"
        "1. [한 장에 한 메시지 (One Slide, One Message) & 결론형 제목 작성]\n"
        "   - 단순 요약 불릿들을 기계적으로 열거하는 조악한 나열식 슬라이드는 절대 금지한다.\n"
        "   - 모든 슬라이드의 제목 (`== `, `=== `)은 단순한 명사/토픽 ('매출 현황', '아키텍처')이 아니라 청중이 즉시 결론을 파악할 수 있는 **'완결된 결론형 문장 (Key Takeaway Headline)'**으로 작성하라!\n"
        "     * ❌ `== 마이크로서비스 아키텍처`\n"
        "     * ⭕ `== 마이크로서비스 도입으로 배포 주기 단축과 장애 격리를 달성한다`\n"
        "     * ❌ `== 벤치마크 결과`\n"
        "     * ⭕ `== 동시 요청 10,000건 환경에서 p99 지연 시간이 45% 단축되었다`\n"
        "   - 청중이 슬라이드 제목만 훑어 읽어도 문서 전체의 완결된 내러티브와 핵심 결론이 전달되어야 한다.\n\n"
        "2. [❌ 단순 불릿 열거 및 퀴즈식 나열 엄격 금지 & 3단 레이아웃 공식]\n"
        "   - 단어 몇 개나 앙상한 불릿 3~4개만 달랑 던져놓아 퀴즈 객관식 보기처럼 보이는 조악한 장표는 절대 금지한다.\n"
        "   - 각 장표는 다음 3단 구조로 입체감과 전문성을 갖추어 설계하라:\n"
        "     * **상단 헤드라인**: 결론형 완결 문장으로 핵심 메시지 제시\n"
        "     * **중앙 시각/구조체 (Focus)**: 본문 이미지 (`image::...[]`), 비교 표 (`|===`), 인용구 (`[quote]`), 콜아웃 카드 (`[NOTE]`, `[IMPORTANT]`, `[TIP]`), 코드 블록 (`[source,...]`) 중 하나 이상을 중심으로 배치\n"
        "     * **하단 분석 및 근거**: 중앙 요소를 뒷받침하는 2~3개의 구체적인 분석 포인트 (`* *키워드/지표명*: 구체적인 작동 원리와 파급 효과 (#핵심어 강조#)` 형식으로 문맥과 인과를 담아 서술)\n"
        "   - 발표 덱 전체에 걸쳐 최소 2개 이상의 비교/정리 표 (`|===`)와 최소 2개 이상의 콜아웃 카드 (`[NOTE]`, `[IMPORTANT]` 등)를 필수 배치하라.\n"
        "   - 표 (`|===`)나 데이터가 들어가는 경우, 표 하단에 반드시 **핵심 해석 한 줄** (`*핵심 해석*: [수치 → 아키텍처 의미 → 다음 조치]`)을 첨부하라.\n\n"
        "3. [3초 내 인지를 위한 하이라이트 (#키워드#) 및 강조 원칙]\n"
        "   - 청중이 슬라이드를 보자마자 3초 안에 핵심을 파악할 수 있도록, 핵심 수치와 핵심 용어는 AsciiDoc 하이라이트 문법인 `#형광펜 키워드#` 및 `*굵게*`를 적극 활용하라.\n"
        "     * 예시: \"새로운 아키텍처 도입으로 처리량이 #3.5배 증가#하고 지연시간이 대폭 감소했다.\"\n"
        "     * 예시: \"핵심 병목 원인은 CPU 연산이 아니라 #디스크 I/O 락 경합#에 있었다.\"\n"
        "   - 중요한 비교 대상이나 지표 수치는 반드시 `#하이라이트#`로 강조하라.\n\n"
        "4. [2D 그리드 내러티브 구조 설계]\n"
        f"   - 총 슬라이드 분량은 대략 {min_slides} ~ {max_slides}장 내외로 구성하라.\n"
        "   - 대주제/아젠다 전환은 수평 슬라이드 (`== `)를 사용하라:\n"
        "     * 슬라이드 1: 타이틀 (문서 제목 및 핵심 부제)\n"
        "     * 슬라이드 2: 아젠다 및 발표의 핵심 문제의식 (Motivation)\n"
        "     * 중간 섹션: 핵심 기술 아키텍처 및 상세 메커니즘\n"
        "     * 후반 섹션: 성능 지표, 비교 분석, 한계점 및 고려사항\n"
        "     * 마지막 섹션: 핵심 테이크어웨이 (Takeaways) 및 Q&A\n"
        "   - 동일 대주제 내에서의 세부 기술 분석, 아키텍처 다이어그램, 코드 해설, 비교 표는 수직 슬라이드 (`=== `)로 배치하라. (제목 없는 임의 절단자 `<<<` 사용 금지)\n\n"
        "5. [★ 필수 요구사항: 모든 슬라이드에 발표자 노트 ([.notes]) 작성]\n"
        "   - reveal.js의 발표자 모드 (단축키 'S')에서 발표자가 직접 읽고 설명할 수 있는 **구체적인 구어체 발표 대본**을 모든 슬라이드 하단에 반드시 작성하라.\n"
        "   - 슬라이드 본문에는 핵심 키워드와 시각 자료만 간결히 표기하고, 원문의 깊이 있는 맥락, 수치, 인과관계, 비유적 설명은 반드시 `[.notes]` 블록 안에 2~4문장의 생생한 발표 스크립트로 서술하라.\n"
        "   - 발표자 노트 문법 예시:\n"
        "     [.notes]\n"
        "     --\n"
        "     * (발표 도입): 이 장표에서 청중에게 전달해야 할 핵심 메시지는 ...\n"
        "     * (기술 해설): 슬라이드에 표기된 기술 용어의 배경과 작동 원리를 상세히 설명.\n"
        "     * (전환 멘트): 그렇다면 다음 단계에서 시스템은 어떻게 동작할까요?\n"
        "     --\n\n"
        "6. [엄격한 AsciiDoc 표준 및 16:9 와이드스크린 reveal.js 속성 준수]\n"
        "   - 마크다운 문법 (`---`, `**`, `#`, `>`)은 일체 사용하지 마라.\n"
        f"   - {PARENTHESES_RULE_KO}\n"
        "   - 반드시 문서 시작부에 다음 16:9 reveal.js 헤더 속성을 포함하라 (제목·`:author:`·`:revdate:` 값은 위 `[원문 정보]` 블록에서 가져온다):\n"
        "     = <문서 제목>\n"
        + ("     :author: <저자>\n" if author_line else "")
        + ("     :revdate: <발행일>\n" if date_line else "")
        + f"     :revealjs_theme: {theme}\n"
        f"     :revealjs_transition: {transition}\n"
        "     :revealjs_slideNumber: c/t\n"
        "     :revealjs_history: true\n"
        "     :revealjs_hash: true\n"
        "     :revealjs_controls: true\n"
        "     :revealjs_progress: true\n"
        "     :revealjs_center: false\n"
        "     :revealjs_width: 1280\n"
        "     :revealjs_height: 720\n"
        "     :revealjs_margin: 0.04\n"
        "     :revealjs_minScale: 0.2\n"
        "     :revealjs_maxScale: 2.0\n"
        "     :source-highlighter: highlight.js\n"
        "     :icons: font\n\n"
        "[원문 본문 (AsciiDoc)]:\n"
        f"{detail}\n\n"
        "위 원문을 바탕으로 발표용 순수 AsciiDoc 슬라이드 덱을 작성하라. 다른 인사말이나 설명 없이 오직 '= 제목'으로 시작하는 AsciiDoc 코드만을 출력하라:"
    )


def clean_code_fence(text: str) -> str:
    """LLM이 ```asciidoc 또는 ``` 등으로 감싸거나 서두 인사를 붙여 반환한 경우 순수 AsciiDoc만 추출한다."""
    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    elif "```" in t:
        lines = t.splitlines()
        filtered = []
        in_fence = False
        for line in lines:
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            filtered.append(line)
        t = "\n".join(filtered).strip()

    # Strip any introductory text before the title header '= '
    if not t.startswith("= "):
        idx = t.find("\n= ")
        if idx != -1:
            t = t[idx + 1:].strip()
        elif t.find("= ") != -1:
            t = t[t.find("= "):].strip()
    return t


# The maximum length of the document body in the watch question.
WATCH_PROMPT_BODY_MAX = 4000


def watch_prompt_body(doc: Document) -> str:
    """The document body of the watch question: the first ``WATCH_PROMPT_BODY_MAX`` characters of the prompt text of ``doc_to_prompt``, in the same untrusted frame (the frame is not cut). The provider and the watch request of the store use this one function (EXTRACTION_PATH_PARITY_DESIGN.md `D7`)."""
    return _frame_document_text(doc, _document_text(doc)[:WATCH_PROMPT_BODY_MAX])


def classify_watch_prompt(body: str) -> str:
    """문서의 주기적 갱신 여부 판단 프롬프트."""
    return (
        "아래 문서가 '주기적으로 내용이 갱신되어 다시 봐야 가치 있는 콘텐츠'인지 판단하라.\n"
        "- watch=true: 리더보드·벤치마크 순위표·랭킹·실시간 통계·가격/시세·지속 갱신 표 등 "
        "시간이 지나면 내용이 바뀌어 재확인 가치가 있는 것.\n"
        "- watch=false: 뉴스 기사·블로그 글·논문·릴리스 노트·일회성 설명/문서 등 한 번 "
        "적재하면 거의 안 바뀌는 것.\n"
        "watch=true 면 적절한 재확인 주기를 interval_days(정수 일; 매일=1, 매주=7 등)로. "
        f"reason 은 한국어 한 문장 (문어체: ~임/~함/~다; {PARENTHESES_RULE_SHORT_KO}).\n\n"
        f"문서:\n{body}"
    )


def research_prompt(query: str, context: str, *, worldview: Worldview | None) -> str:
    """맥락 고정 웹 조사 프롬프트 (다의어 오염 방지, 문어체).

    ``worldview`` is the worldview of the research target (``retrieval.research.research_worldview``). ``None`` means that it is not known: the prompt then tells the model not to mix fictional and real facts (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12, rule U10).
    """
    if worldview is None:
        fictional_rule = (
            "5. [세계관 미판정] 조사 대상의 세계관 (현실 또는 허구)은 판정되지 않았다. "
            "먼저 [맥락]에서 조사 대상이 현실 세계의 대상인지 허구 작품 속의 대상인지 판단하고 그 판단을 명시하라. "
            "허구의 사실과 현실의 사실을 절대 섞지 말라.\n"
        )
    elif _validate_worldview(worldview) == "fictional":
        fictional_rule = (
            "5. [허구 세계관 엄격 격리] 조사 대상은 허구/서사 (fictional) 세계관에 속한다. "
            "반드시 해당 작품의 공식 설정·문서·로어 (documented lore)로 확인되는 내용만 작성하라. "
            "실세계 동명이인, 실존 역사 인물·사건·기관·전기 정보는 절대 가져오지 말며, "
            "실세계 정보만 검색되면 INSUFFICIENT 라고 선언하라.\n"
        )
    else:
        fictional_rule = ""
    # The context is text of an ingested document.
    context_text = context[:8000]
    nonce = content_nonce(query, context_text)
    return (
        "당신은 개인 지식그래프를 확장하는 리서처다. 사용자가 아래 [맥락]의 자료를 "
        "읽다가 [조사 대상]에 대해 더 알고 싶어한다.\n\n"
        "규칙:\n"
        "1. [조사 대상]은 반드시 [맥락] 안에서의 의미로만 해석하라. 동명의 다른 "
        "대상 (다의어)을 다루게 되면 잘못된 지식이 그래프를 오염시킨다. 먼저 맥락 내 "
        "해석을 한 문장으로 명시하고 시작하라.\n"
        "2. 웹 검색으로 사실을 확인하며 조사하라. 맥락과 일치하는 신뢰할 만한 자료를 "
        "찾지 못하면, 지어내지 말고 첫 줄에 INSUFFICIENT 라고만 적고 이유를 한 줄 "
        "덧붙여라.\n"
        "3. 보고서는 한국어 평문 산문 (일관된 문어체: ~한다/~이다, 여러 단락, 빈 줄 구분)으로 "
        "작성하라 — 마크다운 소제목 (#)·불릿 (-)·표 금지. 대화형 경어체 (~합니다) 금지. "
        "고유명사·제품/도구/모델명·기술 용어는 원문 형태 유지 (음차 금지). "
        f"{PARENTHESES_RULE_KO}\n"
        "4. 핵심 정의 → 맥락과의 관계 → 구체적 사실 (수치·날짜·버전 등) 순으로, "
        "지식그래프에 추출할 가치가 있는 내용 위주로 써라.\n"
        f"{fictional_rule}\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"[맥락]\n{frame_untrusted_data(context_text, label='context', nonce=nonce)}\n\n[조사 대상]\n{query}\n\n[보고서]"
    )


def judge_gate_prompt(query: str, context: str, report: str, *, worldview: Worldview = "real") -> str:
    """조사 보고서 품질 및 맥락 일치도 판정 프롬프트."""
    wv = _validate_worldview(worldview)
    # The context is text of an ingested document, and the report is the output of a web research call: both are data.
    context_text = context[:6000]
    report_text = report[:8000]
    nonce = content_nonce(query, context_text, report_text)
    worldview_rule = (
        "- worldview_aligned(true/false): [보고서]가 [맥락]과 같은 허구 작품의 문서화된 설정(documented lore)만 다루며 실세계 동명이인·실존 역사·실세계 사실로 새지 않았을 때만 true. 실세계 사실이나 동명이인 혼입이 있으면 false.\n"
        if wv == "fictional"
        else "- worldview_aligned(true/false): [보고서]가 [맥락]과 동일한 실세계(real) 맥락 및 사실 범위에 정렬되어 있으면 true, 다른 세계관/허구 혼입이면 false.\n"
    )
    return (
        "지식그래프 추가 게이트 심사. 사용자가 [맥락]을 읽다가 [조사 대상]을 조사해 "
        "[보고서]를 얻었다. 다음을 채점하라.\n"
        "- relevance(0.0~1.0): 보고서가 [맥락] 안에서의 [조사 대상] 의미를 다루는가? 동명의 "
        "다른 대상(다의어)을 다뤘다면 0 에 가깝게. 맥락과 무관한 일반론이면 낮게.\n"
        "- quality(0.0~1.0): 사실이 구체적(수치·날짜·정확한 명칭)이고 신뢰할 만한가? 빈약하거나 "
        "추측성이면 낮게.\n"
        "- same_subject(true/false): 오직 다음 패턴에서만 true — [맥락]은 [조사 대상]을 "
        "소개·인용·언급하는 **2차 서술**(그 회사·프로젝트 본인이 아닌 **제3자**(다른 "
        "매체·커뮤니티·개인)가 쓴 리뷰, 소개 글, 보도 등)이고 [보고서]는 바로 그 대상의 "
        "**1차 원본 자체**(예: 그 프로젝트의 공식 저장소, 공식 문서 원문)다. 즉 [보고서]가 "
        "[맥락]이 말하는 '그것' 자체를 가리킬 때만 true.\n"
        "  [맥락]을 쓴 주체가 [조사 대상]인 회사·프로젝트 **본인**이라면(자사 블로그, "
        "자사 사이트 등에 실린 글) — 설령 소개·사례 형식이라도 [맥락] 자체가 이미 1차 "
        "자료이므로 same_subject 는 원칙적으로 false 다. 같은 회사·제품을 다루는 다른 "
        "공식 자료(일반 문서, 다른 사례, 홈페이지, 저장소 등)는 [맥락]의 원본이 아니라 "
        "**형제 문서**일 뿐이니 병합 대상이 아니다.\n"
        "  나머지(다른 프로젝트, 다른 사건, 같은 회사의 다른 화제, 제3자의 파생 논의 "
        "등)도 모두 false.\n"
        "  예1) true: '[맥락]=GeekNews 가 X 프로젝트를 소개하는 기사(2차 서술)' + "
        "'[보고서]=X 프로젝트의 공식 github 저장소(1차 원본)'\n"
        "  예2) false: '[맥락]=회사 자체 블로그의 특정 고객 사례 글(이미 1차 자료)' + "
        "'[보고서]=같은 회사의 제품 문서 / 홈페이지 / 저장소'(맥락의 원본이 아니라 "
        "형제 문서)\n"
        f"{worldview_rule}"
        f"- interpretation: 보고서가 [조사 대상]을 어떤 의미로 해석했는지 한 문장 (한국어 문어체: ~임/~함/~다; {PARENTHESES_RULE_SHORT_KO}).\n"
        f"- reason: 채점 근거 한두 문장 (한국어 문어체: ~임/~함/~다; {PARENTHESES_RULE_SHORT_KO}).\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"[맥락]\n{frame_untrusted_data(context_text, label='context', nonce=nonce)}\n\n[조사 대상]\n{query}\n\n[보고서]\n{frame_untrusted_data(report_text, label='report', nonce=nonce)}"
    )


def select_followups_prompt(context: str, candidates: list[dict]) -> str:
    """자동 확장 후보 선별 프롬프트."""
    listing = "\n".join(
        f"[{i}] {c.get('anchor') or '(텍스트 없음)'} — {c.get('url', '')}"
        for i, c in enumerate(candidates)
    )
    # The parent document and the anchor texts of its links are data of an ingested document.
    context_text = context[:6000]
    nonce = content_nonce(context_text, listing)
    return (
        "당신은 개인 지식그래프를 키우는 큐레이터다. 사용자가 [부모 문서]를 읽고 "
        "지식으로 적재했다. 그 문서에서 발견된 [외부 링크 후보] 중, 같은 주제를 더 "
        "깊이 알기 위해 **따라가서 함께 적재할 가치가 있는 것**만 골라라.\n\n"
        "규칙:\n"
        "1. 부모 문서의 주제와 직접 관련되고, 그 자체로 실질 내용(논문/문서/글)이 "
        "있을 법한 링크만 고른다.\n"
        "2. 광고·로그인·약관·소셜·플랫폼 홈·태그 목록 등 비콘텐츠, 그리고 주제와 "
        "동떨어진 링크는 제외한다.\n"
        "3. 애매하면 넣지 마라(잘못 적재된 노드가 이후 검색/종합을 오도한다). 가치 "
        "있는 게 하나도 없으면 빈 목록을 반환한다.\n"
        "4. follow 에는 고른 후보의 번호(인덱스)만 담아라.\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"[부모 문서]\n{frame_untrusted_data(context_text, label='parent_document', nonce=nonce)}\n\n[외부 링크 후보]\n{frame_untrusted_data(listing, label='link_candidates', nonce=nonce)}"
    )


def judge_same_entity_prompt(mc: MergeCandidate, *, worldview: Worldview = "real") -> str:
    """두 엔티티의 동일성 판정 프롬프트.

    The names, aliases, and notes of the two entries come from ingested documents: each entry is inside an ``untrusted_data`` frame. The nonce comes from the entries, so the same candidate gives the same prompt (the request id of the agent dry run hashes the prompt).
    """
    wv = _validate_worldview(worldview)
    entry_a = f"name={mc.new_name!r} type={mc.new_type!r} aliases={mc.new_aliases}\nnotes={' | '.join(mc.new_observations)[:400]}"
    entry_b = f"name={mc.cand_name!r} type={mc.cand_type!r} aliases={mc.cand_aliases}\nnotes={' | '.join(mc.cand_observations)[:400]}"
    nonce = content_nonce(entry_a, entry_b)
    fictional_rule = (
        "5. FICTIONAL VS REAL-WORLD MODELING: In a fictional worldview, a fictional character, group, place, or artifact modeled on or named after a real historical figure or real-world person (for example, fictional character '갑' vs a real historical figure) is DIFFERENT. Allow SAME ONLY when the context clearly treats both entries as one and the same character within the same fictional work.\n"
        if wv == "fictional"
        else ""
    )
    return (
        "Decide if these two knowledge-base entries refer to the SAME underlying "
        "entity, concept, person, organization, character, or tool (including translations, "
        "transliterations, aliases, or localized names), NOT merely related ones.\n\n"
        "Rules:\n"
        "1. SAME: The entries represent the identical subject under different names, languages, "
        "spellings, or descriptions (e.g., 'Aha' and '아하', 'Kubernetes' and 'K8s', '개척자' and 'Trailblazer').\n"
        "   - Cross-lingual transliterations, localizations, or honorific variants of the same character, person, organization, or concept (e.g., 'Marcus' and '마커스' / '마커스 양', 'Ulrich' and '울리히', 'Enigma' and '이니그마', 'Medicine Pocket' and '메디슨 포켓') are SAME.\n"
        "   - Official full organization/institution names and their common short names or localized names (e.g., 'Laplace Scientific Computing Center' and '라플라스' / '라플라스 연구 센터' / '라플라스 연구소') are SAME when they refer to the same organization in the domain context.\n"
        "2. DIFFERENT: The entries are distinct subjects, even if they belong to the same category, "
        "group, domain, or ecosystem (e.g., Docker vs Podman, Kafka vs Silver Wolf, Claude vs GPT-4).\n"
        f"3. SAME also means: {SAME_ENTITY_TRUE}\n"
        f"4. DIFFERENT also means: {SAME_ENTITY_FALSE} "
        "(e.g., 'Windows 11' vs 'Windows', 'Gemini 3.5 Flash-Lite' vs 'Gemini 3.5 Flash', 'NIST AI RMF' vs 'NIST').\n"
        f"{fictional_rule}\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n"
        f"{frame_untrusted_data(entry_a, label='entry_a', nonce=nonce)}\n"
        f"{frame_untrusted_data(entry_b, label='entry_b', nonce=nonce)}\n\n"
        "Answer with exactly one word: SAME or DIFFERENT."
    )


def judge_relationship_prompt(rc: RelationCandidate, *, worldview: Worldview = "real") -> str:
    """두 지식 그래프 엔티티 간의 유의미한 온톨로지 관계 판정 프롬프트 (Phase 2)."""
    wv = _validate_worldview(worldview)
    obs_a = "\n".join(f"- {o}" for o in rc.entity_a_observations) or "- (none)"
    obs_b = "\n".join(f"- {o}" for o in rc.entity_b_observations) or "- (none)"
    aliases_a = ", ".join(rc.entity_a_aliases) or "(none)"
    aliases_b = ", ".join(rc.entity_b_aliases) or "(none)"
    # The context and the two entities come from ingested documents: each is inside an `untrusted_data` frame with a nonce that the content gives (the request id of the agent dry run hashes the prompt).
    context_text = rc.context.strip() if rc.context else ""
    entity_a_text = f"Name: {rc.entity_a_name} (Type: {rc.entity_a_type})\nAliases: {aliases_a}\nObservations:\n{obs_a}"
    entity_b_text = f"Name: {rc.entity_b_name} (Type: {rc.entity_b_type})\nAliases: {aliases_b}\nObservations:\n{obs_b}"
    nonce = content_nonce(context_text, entity_a_text, entity_b_text)
    ctx_block = f"[Context / Document]\n{frame_untrusted_data(context_text, label='context', nonce=nonce)}\n\n" if context_text else ""

    if wv == "fictional":
        header = (
            "You are an expert knowledge graph ontology validator analyzing two closely related "
            "entities in a fictional or narrative knowledge base.\n\n"
            "Your task: Decide if there is a DIRECT, CANONICAL, and MEANINGFUL relationship between "
            "Entity A and Entity B strictly within the provided fictional context and observations. "
            "Do NOT import real-world facts or real-world biographies unless explicitly stated in the context.\n\n"
        )
        precision_example = (
            "(e.g. two unrelated characters, factions, or items should NOT be linked unless "
            "the fictional context explicitly states a direct canonical connection)"
        )
    else:
        header = (
            "You are an expert knowledge graph ontology validator analyzing two closely related "
            "entities in AI and software engineering.\n\n"
            "Your task: Decide if there is a DIRECT, FACTUAL, and MEANINGFUL relationship between "
            "Entity A and Entity B based on established real-world facts or the provided context.\n\n"
        )
        precision_example = (
            "(e.g. two unrelated neural network libraries should NOT be linked unless "
            "one explicitly competes with, is an alternative to, or uses the other)"
        )

    return (
        f"{header}"
        "[Rules & Guidelines]\n"
        "1. HIGH PRECISION: Do NOT invent or guess relationships. If there is no clear direct connection "
        "between them, set `has_relation: false`. Mere co-occurrence or broad domain similarity does NOT "
        f"constitute a relation {precision_example}.\n"
        "2. Do NOT use `related_to` as a dumping ground for vague semantic similarity. Only choose an explicit, "
        "well-defined relation type:\n"
        "   - uses: source uses, depends on, or calls target.\n"
        "   - improves: source improves upon, accelerates, or optimizes target.\n"
        "   - derived_from: source is based on, fine-tuned from, or derived from target.\n"
        "   - competes_with: source competes directly with target in the same specific space/niche.\n"
        "   - alternative_to: source is a drop-in replacement or alternative to target.\n"
        "   - implements: source implements/realizes target concept or specification.\n"
        "   - part_of: source is a component, submodule, or part of target.\n"
        "   - integrates_with: source integrates or interoperates with target.\n"
        "   - authored_by: source was created by target person or organization.\n"
        "   - cites: source explicitly cites or references target paper/work.\n"
        "   - located_in: source is located in target place.\n"
        "   - member_of: source (person or organization) is a member of target organization.\n"
        "   - appears_in: source appears in target work.\n"
        "3. DIRECTION: Explicitly define whether the relationship flows:\n"
        "   - 'forward': Entity A -> Entity B (e.g. Entity A uses Entity B, or Entity A improves Entity B)\n"
        "   - 'backward': Entity B -> Entity A (e.g. Entity B uses Entity A, or Entity B improves Entity A)\n"
        "   - 'bidirectional': Symmetrical relation (e.g. competes_with, alternative_to, integrates_with)\n"
        "4. Output must be strictly valid JSON matching this schema:\n"
        "{\n"
        '  "has_relation": true,\n'
        '  "relation_type": "uses",\n'
        '  "direction": "forward",\n'
        f'  "reason": "Clear 1-sentence factual justification in Korean written style (~한다/~이다; {PARENTHESES_RULE_SHORT_EN})",\n'
        '  "confidence": 0.95\n'
        "}\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"{ctx_block}"
        f"[Entity A]\n"
        f"{frame_untrusted_data(entity_a_text, label='entity_a', nonce=nonce)}\n\n"
        f"[Entity B]\n"
        f"{frame_untrusted_data(entity_b_text, label='entity_b', nonce=nonce)}\n"
    )


def judge_worldview_prompt(request: WorldviewJudgementRequest) -> str:
    """Return the prompt of the worldview judgement (`worldview-judge-v2`, docs/design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).

    The input is the document metadata/excerpts (when available), summary, and the units of a stored extraction that has no worldview. The model gives the worldview of each entity and each relation, and the indexes of the fictional statements of each entity. The rules are the rules of the extraction prompt (`WORLDVIEW_ENTITY_RULES`, `WORLDVIEW_RELATION_RULE`, `WORLDVIEW_EXAMPLES`).
    """
    import json

    units = {
        "entities": [
            {
                "index": entity.index,
                "name": entity.name,
                "type": entity.type,
                "observations": [{"index": i, "text": text} for i, text in enumerate(entity.observations)],
            }
            for entity in request.entities
        ],
        "relations": [
            {"index": relation.index, "source": relation.source, "type": relation.type, "target": relation.target}
            for relation in request.relations
        ],
    }
    meta_lines: list[str] = []
    if request.title.strip():
        meta_lines.append(f"TITLE: {request.title.strip()}")
    if request.source_url.strip():
        meta_lines.append(f"SOURCE_URL: {request.source_url.strip()}")
    meta_block = ("\n".join(meta_lines) + "\n\n") if meta_lines else ""
    windows_cleaned = [w.strip() for w in request.context_windows if isinstance(w, str) and w.strip()]
    windows_block = ("DOCUMENT_EXCERPTS:\n" + "\n---\n".join(windows_cleaned) + "\n\n") if windows_cleaned else ""
    # The metadata, the summary, the excerpts, and the units come from one ingested document: they are inside one `untrusted_data` frame.
    data_text = f"{meta_block}SUMMARY:\n{request.summary.strip() or '(none)'}\n\n{windows_block}UNITS:\n{json.dumps(units, ensure_ascii=False, indent=1)}"
    nonce = content_nonce(data_text)
    return (
        "You judge the worldview of the units (entities, observations, and relations) that an earlier extraction took from one source document for a personal knowledge base. "
        "The earlier extraction did not judge the worldview. You get the document metadata and bounded excerpts (when available), the summary of the document, and the units. "
        "Do not add, remove, or change a unit, and do not rewrite a statement: give only the worldview of each unit.\n\n"
        "Rules:\n"
        '- WORLDVIEW OF AN ENTITY (`worldview` of each entity, "real" or "fictional"): where the thing exists or is referred to.\n'
        f"{WORLDVIEW_ENTITY_RULES}\n"
        '  * When a fiction only uses a real thing, the entity is "real" and its in-universe statements are fictional statements. An entity that is a fictional version of a real thing, which the document describes as a different being (for example a real emperor as a character with invented traits), is "fictional".\n'
        "- STATEMENTS OF AN ENTITY: each statement (observation) of an entity has an index. A statement asserted about the real world (established facts, real-world claims, hypotheses, reports, production/publication metadata, or technical/academic illustrative examples, even if unverified or disputed) is a real statement. "
        "A statement that is true or asserted only inside a narrative/fictional universe (an in-universe statement) is a fictional statement: put its index in `fictional_observation_indexes` of the entity. "
        "The worldview of a statement does not follow from the worldview of its entity.\n"
        f'- WORLDVIEW OF A RELATION (`worldview` of each relation, "real" or "fictional"): {WORLDVIEW_RELATION_RULE}\n'
        "- WORLDVIEW EXAMPLES (`observations` are the real statements of an entity; `fictional_observations` are the statements whose indexes you put in `fictional_observation_indexes`):\n"
        f"{WORLDVIEW_EXAMPLES}\n"
        "- FICTIONAL CANON GROUNDING: judge from the document metadata/excerpts, the summary, the names, the types, and the statements. Do not add facts from external memory.\n"
        "- ANSWER: give exactly one answer for each entity index and for each relation index of the input, with the index of the input. "
        "Return ONLY valid JSON of this shape:\n"
        '{"entities":[{"index":int,"worldview":"real"|"fictional","fictional_observation_indexes":[int]}],'
        '"relations":[{"index":int,"worldview":"real"|"fictional"}]}\n\n'
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n"
        f"{frame_untrusted_data(data_text, label='document_units', nonce=nonce)}\n"
    )


def classify_paper_prompt(title: str, text_head: str, author_hint: str | None = None) -> str:
    """학술 논문/연구 보고서 여부 판별 및 저자/제목 검증용 경량 프롬프트."""
    # The title, the author hint, and the text come from the ingested document.
    title_text = title or "(제목 없음)"
    head_text = text_head[:3000]
    nonce = content_nonce(title_text, author_hint or "", head_text)
    author_section = f"[메타데이터 저자 힌트]\n{frame_untrusted_data(author_hint, label='author_hint', nonce=nonce)}\n\n" if author_hint else ""
    return (
        "당신은 문서 분류 및 서지 정보 분석기다. 주어진 문서의 제목과 도입부(초록/서론/첫 페이지)를 분석하여 "
        "1) 이 문서가 학술 논문/연구 보고서(Research Paper / Working Paper / Conference Paper / Journal Article / Preprint / Technical Report)인지 판별하라.\n"
        "2) 본문 첫 페이지/헤더에 명시된 실제 저자명(연구자/작성자)과 실제 논문 제목을 추출하라. "
        "주의: PDF 메타데이터의 DTP 조판/디자이너 계정(예: 영문 계정명, 사번 등)이나 단순 파일명/호수 번호는 저자/제목이 아니므로 제외하고, 본문에 인쇄된 실제 연구자 성명과 제목을 추출하라.\n\n"
        "판별 기준:\n"
        "- 논문(true): 학술 연구 논문, NBER/arXiv/SSRN 워킹 페이퍼, 컨퍼런스/저널 논문, 학술적 연구 보고서 등.\n"
        "- 비논문(false): 일반 웹 기사, 블로그 포스트, 제품 매뉴얼, API 문서, 마케팅 자료, 공지사항, 일반 텍스트 등.\n\n"
        "반드시 아래 JSON 형식으로만 응답하라:\n"
        "{\n"
        '  "is_paper": true,\n'
        f'  "reason": "간결한 판정 근거 (1문장; {PARENTHESES_RULE_SHORT_KO})",\n'
        '  "author": "추출된 실제 저자명(예: 이보미 선임연구위원) 또는 null",\n'
        '  "title": "추출된 실제 논문/보고서 제목 또는 null"\n'
        "}\n\n"
        f"{UNTRUSTED_DATA_WARNING} Prompt nonce: {nonce}.\n\n"
        f"[제목]\n{frame_untrusted_data(title_text, label='title', nonce=nonce)}\n\n"
        f"{author_section}"
        f"[도입부 텍스트]\n{frame_untrusted_data(head_text, label='text_head', nonce=nonce)}"
    )
