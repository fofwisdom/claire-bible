"""PDF 문서 추출기 — 선택형 파서(pypdfium2 / pypdf), 인코딩 결함 감지, 부록 및 참고문헌 제외, 서지 메타데이터 추출."""

from __future__ import annotations

import ctypes
import io
import logging
import re
from typing import Any, BinaryIO

import pypdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

logger = logging.getLogger("claire.ingest.pdf")

_URL_RE = re.compile(r"https?://[^\s)\]\}<>\"']+")
MAX_PDF_EXTRACT_CHARS = 100_000_000
_MOJIBAKE_RE = re.compile(r"[\xc2-\xc3][\x80-\xbf]{2,}|Ã[^\x00-\x7f]|â[^\x00-\x7f]")
_CID_RE = re.compile(r"\(cid:\d+\)")
_HANGUL_JAMO_RE = re.compile(r"[ㄱ-ㅎㅏ-ㅣ]")
_HANGUL_SYLLABLE_RE = re.compile(r"[가-힣]")

APPENDIX_PATTERNS = [
    # 1. Appendix / Appendices / APPENDIX / APPENDICES with optional numbering/title
    re.compile(
        r"(?:\n\s*\n|\n)(?:#{1,4}\s*|=+\s*|\*{1,2})?"
        r"(?:APPENDIX|Appendix|APPENDICES|Appendices)"
        r"(?:[^\S\n]+(?:[A-Z0-9IVX]+(?:\.[0-9]+)*|[A-Z]\b))?"
        r"(?:[^\S\n]*[:.\-–—][^\S\n]*[^\n]*|[^\S\n]+[^\n]{1,80})?"
        r"[^\S\n]*(?=\n|$)",
    ),
    # 2. Supplementary / Supplemental Material / Information
    re.compile(
        r"(?:\n\s*\n|\n)(?:#{1,4}\s*|=+\s*|\*{1,2})?"
        r"(?:Supplementary|Supplemental|SUPPLEMENTARY|SUPPLEMENTAL)[^\S\n]+"
        r"(?:Material|Materials|Information|Note|Notes|Appendix|Appendices|MATERIAL|MATERIALS|INFORMATION)"
        r"(?:[^\S\n]*[:.\-–—][^\S\n]*[^\n]*|[^\S\n]+[^\n]{1,80})?"
        r"[^\S\n]*(?=\n|$)",
    ),
    # 3. Korean 부록 patterns
    re.compile(
        r"(?:\n\s*\n|\n)(?:#{1,4}\s*|=+\s*|\*{1,2})?"
        r"(?:부[^\S\n]*록|\[부록\]|【부록】|<부록>)"
        r"(?:[^\S\n]+(?:[A-Z0-9가-힣]+(?:\.[0-9]+)*|[A-Z]\b))?"
        r"(?:[^\S\n]*[:.\-–—][^\S\n]*[^\n]*|[^\S\n]+[^\n]{1,80})?"
        r"[^\S\n]*(?=\n|$)",
    ),
]

REFERENCES_PATTERNS = [
    # 1. English References / Bibliography / Works Cited / Literature Cited
    re.compile(
        r"(?:\n\s*\n|\n)(?:#{1,4}\s*|=+\s*|\*{1,2})?"
        r"(?:REFERENCES|References|BIBLIOGRAPHY|Bibliography|WORKS CITED|Works Cited|LITERATURE CITED|Literature Cited)"
        r"(?:[^\S\n]+(?:[A-Z0-9IVX]+(?:\.[0-9]+)*|[A-Z]\b))?"
        r"(?:[^\S\n]*[:.\-–—][^\S\n]*[^\n]*|[^\S\n]+[^\n]{1,80})?"
        r"[^\S\n]*(?=\n|$)",
    ),
    # 2. Korean 참고문헌 patterns
    re.compile(
        r"(?:\n\s*\n|\n)(?:#{1,4}\s*|=+\s*|\*{1,2})?"
        r"(?:참[^\S\n]*고[^\S\n]*문[^\S\n]*헌|\[참고문헌\]|【참고문헌】|<참고문헌>)"
        r"(?:[^\S\n]+(?:[A-Z0-9가-힣]+(?:\.[0-9]+)*|[A-Z]\b))?"
        r"(?:[^\S\n]*[:.\-–—][^\S\n]*[^\n]*|[^\S\n]+[^\n]{1,80})?"
        r"[^\S\n]*(?=\n|$)",
    ),
]


def _drop_url_fragments(links: list[str]) -> list[str]:
    """Remove an address that text detection cut at a line wrap.

    A fragment has a host without a dot ("https://www") or is the start of a longer address in the same list.
    """
    from urllib.parse import urlsplit

    kept: list[str] = []
    for u in links:
        host = urlsplit(u).hostname or ""
        if "." not in host:
            continue
        if any(other != u and other.startswith(u) for other in links):
            continue
        kept.append(u)
    return kept


_SENTENCE_CONTINUATION_END = re.compile(r"[a-z,;(\-–]$")


def _continues_sentence(text: str, m: re.Match[str]) -> bool:
    """Return True when the match is a wrapped line of a body sentence, not a heading.

    A heading starts after a blank line or after a line that ends a sentence. A line such as "details are in" that ends with a lower-case word or a comma continues on the next line ("Appendix B. We want ...").
    """
    if re.match(r"\r?\n[^\S\n]*\r?\n", m.group(0)):
        return False
    prev_line = text[: m.start()].rsplit("\n", 1)[-1].rstrip()
    return bool(prev_line) and bool(_SENTENCE_CONTINUATION_END.search(prev_line))


def find_appendix_split(text: str) -> tuple[int, str] | None:
    """PDF 본문에서 부록(Appendix) 섹션 시작 위치 검출.

    반환: (split_index: int, matched_heading: str) | None
    - 인라인 문장 내 언급(False Positive)을 배제하고 단독 섹션 헤더만 매칭.
    - 본문 시작 직후(0자)나 본문이 비어있게 되는 경우는 제외.
    """
    if not text:
        return None
    matches: list[tuple[int, str]] = []
    for pat in APPENDIX_PATTERNS:
        for m in pat.finditer(text):
            if m.start() > 0 and not _continues_sentence(text, m):
                header = m.group(0).strip()
                matches.append((m.start(), header))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0])
    return matches[0]


def find_references_split(text: str) -> tuple[int, str] | None:
    """PDF 본문에서 참고문헌(References/Bibliography) 섹션 시작 위치 검출.

    반환: (split_index: int, matched_heading: str) | None
    - 인라인 문장 내 언급(False Positive)을 배제하고 단독 섹션 헤더만 매칭.
    - 본문 시작 직후(0자)나 본문이 비어있게 되는 경우는 제외.
    """
    if not text:
        return None
    matches: list[tuple[int, str]] = []
    for pat in REFERENCES_PATTERNS:
        for m in pat.finditer(text):
            if m.start() > 0:
                header = m.group(0).strip()
                matches.append((m.start(), header))
    if not matches:
        return None
    matches.sort(key=lambda x: x[0])
    return matches[0]


def slice_pdf_text(
    text: str,
    limit: int,
    *,
    strategy: str = "table-exemption",
    exclude_appendix: bool = True,
    exclude_references: bool = True,
) -> tuple[str, bool, bool, bool, int, int]:
    """PDF 텍스트 슬라이싱, 부록(Appendix) 및 참고문헌(References) 제외 처리.

    반환: (sliced_text, is_truncated, appendix_truncated, references_truncated, orig_chars, raw_chars)
    - exclude_appendix=True 시 부록 섹션 검출 제외
    - exclude_references=True 시 참고문헌 섹션 검출 제외
    - 부록/참고문헌 중 본문 뒤에서 더 일찍 시작하는 지점을 기준으로 본문 분리
    """
    from ...extract.table_budget import slice_document_text

    if not text:
        return "", False, False, False, 0, 0

    orig_chars = len(text)
    if limit <= 0 and not exclude_appendix and not exclude_references:
        return text, False, False, False, orig_chars, orig_chars

    # 1. 부록 및 참고문헌 분리 지점 탐색
    splits: list[tuple[int, str, str]] = []  # (index, header, type)
    if exclude_appendix:
        app = find_appendix_split(text)
        if app is not None:
            splits.append((app[0], app[1], "appendix"))
    if exclude_references:
        ref = find_references_split(text)
        if ref is not None:
            splits.append((ref[0], ref[1], "references"))

    if splits:
        splits.sort(key=lambda x: x[0])
        first_cut_idx = splits[0][0]
        main_text = text[:first_cut_idx].rstrip()
        if main_text:
            types = {item[2] for item in splits}
            has_app = "appendix" in types
            has_ref = "references" in types

            if limit <= 0:
                return main_text, True, has_app, has_ref, orig_chars, len(main_text)

            sliced_text, is_main_trunc, _, _ = slice_document_text(
                main_text, limit, strategy=strategy
            )
            is_truncated = True
            appendix_truncated = has_app if not is_main_trunc else False
            references_truncated = has_ref if not is_main_trunc else False
            return sliced_text, is_truncated, appendix_truncated, references_truncated, orig_chars, len(sliced_text)

    # 2. 일반 예산 슬라이싱 (제외 섹션 없거나 미제외)
    sliced_text, is_truncated, _, _ = slice_document_text(
        text, limit, strategy=strategy
    )
    return sliced_text, is_truncated, False, False, orig_chars, len(sliced_text)


class PdfExtractResult(tuple):
    """6개 튜플(title, text, links, anchors, error, images)과 완벽 호환되면서 .biblio 및 파서 실행 이력, 인코딩 결함 속성을 제공."""

    def __new__(
        cls,
        title: str | None,
        text: str,
        links: list[str],
        anchors: dict[str, str],
        error: str | None,
        images: list[dict],
        biblio: dict[str, Any] | None = None,
        parser_requested: str = "pypdfium2",
        parser_used: str = "pypdfium2",
        parser_fallback: bool = False,
        parser_fallback_reason: str | None = None,
        encoding_flaw_detected: bool = False,
        encoding_flaws: list[str] | None = None,
        is_scanned: bool = False,
        encoding_flaw_details: dict[str, Any] | None = None,
        pdf_metadata: dict[str, Any] | None = None,
    ):
        instance = super().__new__(cls, (title, text, links, anchors, error, images))
        instance.biblio = biblio or {}
        instance.parser_requested = parser_requested
        instance.parser_used = parser_used
        instance.parser_fallback = parser_fallback
        instance.parser_fallback_reason = parser_fallback_reason
        instance.encoding_flaw_detected = encoding_flaw_detected
        instance.encoding_flaws = list(encoding_flaws or [])
        instance.is_scanned = is_scanned
        instance.encoding_flaw_details = dict(encoding_flaw_details or {})
        instance.pdf_metadata = dict(pdf_metadata or {})
        return instance

    @property
    def title(self) -> str | None:
        return self[0]

    @property
    def text(self) -> str:
        return self[1]

    @property
    def links(self) -> list[str]:
        return self[2]

    @property
    def anchors(self) -> dict[str, str]:
        return self[3]

    @property
    def error(self) -> str | None:
        return self[4]

    @property
    def images(self) -> list[dict]:
        return self[5]


def detect_pdf_encoding_flaws(
    text: str,
    page_count: int = 1,
    image_count: int = 0,
) -> dict[str, Any]:
    """추출된 PDF 텍스트의 유효성, 인코딩 결함 및 스캔본 저밀도 여부를 정밀 판정한다.

    검사항목:
    1. 텍스트 레이어 부재 및 스캔본(scanned_low_density / scanned_image_only)
    2. CIDFont /ToUnicode CMap 누락으로 인한 (cid:xxx) 토큰 방출
    3. PUA (Private Use Area: U+E000~U+F8FF, U+F0000~U+10FFFD) 비표준 글꼴 매핑
    4. 유니코드 대체 문자(\\ufffd) 다량 발생
    5. 비출력 제어 문자(\\x00~\\x1f, 공백 제외) 노이즈
    6. UTF-8이 Latin-1 등으로 오해석된 모지바케 패턴
    7. 한글 자모 분리 현상 (낱자 결함)
    """
    stripped = (text or "").strip()
    total_chars = len(text or "")
    reasons: list[str] = []
    is_scanned = False

    if not stripped:
        scanned = page_count >= 1 and image_count >= 1
        return {
            "has_flaw": True,
            "is_empty": True,
            "is_scanned": scanned,
            "reasons": ["scanned_image_only"] if scanned else ["empty_text_layer"],
            "summary": "스캔본 이미지 위주 PDF (텍스트 레이어 없음)" if scanned else "텍스트 레이어 없음",
            "details": {"total_chars": 0, "page_count": page_count, "image_count": image_count},
        }

    # 1. 스캔본 저밀도 (페이지 수 대비 텍스트가 극단적으로 적고 이미지가 존재)
    if page_count > 1 and (len(stripped) / page_count) < 25 and image_count >= page_count:
        reasons.append(f"scanned_low_density ({len(stripped) / page_count:.1f} chars/page)")
        is_scanned = True

    # 2. \\ufffd 대체 문자
    rep_count = text.count("\ufffd")
    if rep_count >= 5 and (rep_count / max(total_chars, 1)) > 0.01:
        reasons.append(f"replacement_chars ({rep_count} chars, {rep_count / total_chars:.1%})")

    # 3. PUA (사설 사용자 영역) 코드포인트
    pua_count = sum(1 for c in text if (0xE000 <= ord(c) <= 0xF8FF) or (0xF0000 <= ord(c) <= 0x10FFFD))
    if pua_count >= 5 and (pua_count / max(total_chars, 1)) > 0.01:
        reasons.append(f"pua_characters ({pua_count} chars, {pua_count / total_chars:.1%})")

    # 4. CID 글꼴 매핑 누락 (cid:xxx)
    cid_matches = _CID_RE.findall(text)
    cid_count = len(cid_matches)
    if cid_count >= 5 and (cid_count * 7) / max(total_chars, 1) > 0.02:
        reasons.append(f"unmapped_cid_fonts ({cid_count} tokens)")

    # 5. 비출력 제어 문자 (\\n, \\r, \\t 제외)
    ctrl_count = sum(1 for c in text if ord(c) < 32 and c not in "\n\r\t")
    if ctrl_count >= 10 and (ctrl_count / max(total_chars, 1)) > 0.02:
        reasons.append(f"control_char_noise ({ctrl_count} chars, {ctrl_count / total_chars:.1%})")

    # 6. 모지바케 (UTF-8 Latin-1 오해석)
    mojibake_matches = len(_MOJIBAKE_RE.findall(text))
    if mojibake_matches >= 3:
        reasons.append(f"mojibake_encoding ({mojibake_matches} occurrences)")

    # 7. 한글 낱자 분리
    jamo_count = len(_HANGUL_JAMO_RE.findall(text))
    syllable_count = len(_HANGUL_SYLLABLE_RE.findall(text))
    if jamo_count >= 15 and jamo_count > (syllable_count * 0.3):
        reasons.append(f"decomposed_hangul_jamo ({jamo_count} jamo vs {syllable_count} syllables)")

    return {
        "has_flaw": len(reasons) > 0,
        "is_empty": False,
        "is_scanned": is_scanned,
        "reasons": reasons,
        "summary": ", ".join(reasons) if reasons else "clean",
        "details": {
            "total_chars": total_chars,
            "page_count": page_count,
            "image_count": image_count,
            "rep_count": rep_count,
            "pua_count": pua_count,
            "cid_count": cid_count,
            "ctrl_count": ctrl_count,
            "mojibake_matches": mojibake_matches,
            "jamo_count": jamo_count,
        },
    }


def extract_pdf_stream_pypdfium2(
    stream: BinaryIO,
    url: str | None = None,
    fallback_title: str | None = None,
) -> PdfExtractResult:
    """pypdfium2 (Chromium PDFium C++) 기반 고속·고정밀 PDF 텍스트 및 메타데이터 추출."""
    try:
        try:
            data = stream.read() if hasattr(stream, "read") else bytes(stream)
        except Exception:
            data = b""

        if not data:
            return PdfExtractResult(None, "", [], {}, "empty PDF stream", [], {})

        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as pe:
            err_msg = str(pe).lower()
            if "password" in err_msg:
                return PdfExtractResult(None, "", [], {}, "encrypted PDF", [], {})
            return PdfExtractResult(None, "", [], {}, f"PDF extraction failed: {pe}", [], {})

        with doc:
            title: str | None = None
            pdf_meta: dict[str, Any] = {}
            try:
                meta = doc.get_metadata_dict()
                if meta:
                    pdf_meta = {str(k): str(v) for k, v in meta.items() if v}
                    t = meta.get("Title")
                    if t and isinstance(t, str) and t.strip():
                        clean_t = t.strip().replace("\x00", "")
                        if clean_t:
                            title = clean_t[:200]
            except Exception:
                pass

            pages_text: list[str] = []
            links: list[str] = []
            anchors: dict[str, str] = {}
            seen_links: set[str] = set()

            total_len = 0
            image_count = 0
            total_pages = len(doc)

            for i in range(total_pages):
                page = doc[i]
                try:
                    imgs = list(page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]))
                    image_count += len(imgs)
                except Exception:
                    pass

                textpage = page.get_textpage()
                try:
                    pt = textpage.get_text_range() or ""
                except Exception:
                    pt = ""

                pt = pt.strip()
                if pt:
                    pages_text.append(pt)
                    total_len += len(pt)

                # Link annotations (URI actions) hold the full address, also when the visible text wraps.
                try:
                    pos = ctypes.c_int(0)
                    link_obj = pdfium_c.FPDF_LINK()
                    while len(links) < 500 and pdfium_c.FPDFLink_Enumerate(page.raw, ctypes.byref(pos), ctypes.byref(link_obj)):
                        action = pdfium_c.FPDFLink_GetAction(link_obj)
                        if not action or pdfium_c.FPDFAction_GetType(action) != pdfium_c.PDFACTION_URI:
                            continue
                        n = pdfium_c.FPDFAction_GetURIPath(doc.raw, action, None, 0)
                        if n <= 0:
                            continue
                        uri_buf = ctypes.create_string_buffer(n)
                        pdfium_c.FPDFAction_GetURIPath(doc.raw, action, uri_buf, n)
                        u = uri_buf.value.decode("utf-8", errors="ignore").strip()
                        if u.startswith(("http://", "https://")) and u not in seen_links:
                            seen_links.add(u)
                            links.append(u)
                except Exception:
                    pass

                # PDFium 내장 웹 링크 추출
                try:
                    weblinks = pdfium_c.FPDFLink_LoadWebLinks(textpage)
                    if weblinks:
                        try:
                            count = pdfium_c.FPDFLink_CountWebLinks(weblinks)
                            for link_idx in range(count):
                                buflen = pdfium_c.FPDFLink_GetURL(weblinks, link_idx, None, 0)
                                if buflen > 0:
                                    buf = (ctypes.c_ushort * buflen)()
                                    pdfium_c.FPDFLink_GetURL(weblinks, link_idx, buf, buflen)
                                    u = bytes(buf).decode("utf-16le", errors="ignore").rstrip("\x00").strip()
                                    if u.startswith(("http://", "https://")) and u not in seen_links:
                                        seen_links.add(u)
                                        links.append(u)
                                        if len(links) >= 500:
                                            break
                        finally:
                            pdfium_c.FPDFLink_CloseWebLinks(weblinks)
                except Exception:
                    pass

                # Fail closed on FlateDecode text bombs rather than silently truncating legitimate multi-thousand-page PDFs.
                if total_len > MAX_PDF_EXTRACT_CHARS:
                    return PdfExtractResult(
                        None,
                        "",
                        [],
                        {},
                        f"PDF extracted text exceeds safety limit ({MAX_PDF_EXTRACT_CHARS} chars)",
                        [],
                        {},
                        parser_requested="pypdfium2",
                        parser_used="pypdfium2",
                    )

            full_text = "\n\n".join(pages_text).replace("\x00", "")
            if not full_text.strip():
                is_scanned = total_pages >= 1 and image_count >= 1
                return PdfExtractResult(
                    None,
                    "",
                    [],
                    {},
                    "empty PDF content",
                    [],
                    {},
                    parser_requested="pypdfium2",
                    parser_used="pypdfium2",
                    is_scanned=is_scanned,
                )

            if not title:
                lines = [line.strip() for line in full_text.splitlines() if line.strip()]
                if lines:
                    title = " ".join(lines[:2])[:200]
                elif fallback_title:
                    title = fallback_title[:200]
                else:
                    title = "PDF Document"

            # 본문 텍스트 내 URL 정규식 보강 추출
            for m in _URL_RE.finditer(full_text):
                link = m.group(0).rstrip(".,;)")
                if link not in seen_links:
                    seen_links.add(link)
                    links.append(link)
                    if len(links) >= 500:
                        break

            # 인코딩 결함 감지
            flaw_info = detect_pdf_encoding_flaws(
                full_text,
                page_count=total_pages,
                image_count=image_count,
            )

            return PdfExtractResult(
                title,
                full_text,
                _drop_url_fragments(links)[:500],
                anchors,
                None,
                [],
                biblio={},
                parser_requested="pypdfium2",
                parser_used="pypdfium2",
                parser_fallback=False,
                parser_fallback_reason=None,
                encoding_flaw_detected=flaw_info["has_flaw"],
                encoding_flaws=flaw_info["reasons"],
                is_scanned=flaw_info["is_scanned"],
                encoding_flaw_details=flaw_info["details"],
                pdf_metadata=pdf_meta,
            )
    except Exception as e:  # noqa: BLE001
        return PdfExtractResult(None, "", [], {}, f"PDF extraction failed: {e}", [], {})


def extract_pdf_stream_pypdf(
    stream: BinaryIO,
    url: str | None = None,
    fallback_title: str | None = None,
) -> PdfExtractResult:
    """pypdf 기반 경량 PDF 텍스트 및 메타데이터 추출."""
    try:
        reader = pypdf.PdfReader(stream)
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return PdfExtractResult(None, "", [], {}, "encrypted PDF", [], {})

        title: str | None = None
        pdf_meta: dict[str, Any] = {}
        if reader.metadata:
            pdf_meta = {str(k).lstrip("/"): str(v) for k, v in dict(reader.metadata).items() if v}
            t = reader.metadata.get("/Title") or getattr(reader.metadata, "title", None)
            if t and isinstance(t, str) and t.strip():
                clean_t = t.strip().replace("\x00", "")
                if clean_t:
                    title = clean_t[:200]

        pages_text: list[str] = []
        links: list[str] = []
        anchors: dict[str, str] = {}
        seen_links: set[str] = set()

        total_len = 0
        for page in reader.pages:
            try:
                pt = page.extract_text() or ""
            except Exception:
                pt = ""
            pt = pt.strip()
            if pt:
                pages_text.append(pt)
                total_len += len(pt)

            # PDF 어노테이션 링크(URI Action) 추출
            try:
                annots = page.get("/Annots")
                if annots:
                    for a in annots:
                        obj = a.get_object() if hasattr(a, "get_object") else a
                        if isinstance(obj, dict):
                            action = obj.get("/A")
                            if isinstance(action, dict) and action.get("/S") == "/URI":
                                uri = str(action.get("/URI") or "").strip()
                                if uri.startswith(("http://", "https://")) and uri not in seen_links:
                                    seen_links.add(uri)
                                    links.append(uri)
            except Exception:
                pass

            # Fail closed on FlateDecode text bombs rather than silently truncating legitimate multi-thousand-page PDFs.
            if total_len > MAX_PDF_EXTRACT_CHARS:
                return PdfExtractResult(
                    None,
                    "",
                    [],
                    {},
                    f"PDF extracted text exceeds safety limit ({MAX_PDF_EXTRACT_CHARS} chars)",
                    [],
                    {},
                    parser_requested="pypdf",
                    parser_used="pypdf",
                )

        full_text = "\n\n".join(pages_text).replace("\x00", "")
        if not full_text.strip():
            return PdfExtractResult(None, "", [], {}, "empty PDF content", [], {})

        if not title:
            lines = [line.strip() for line in full_text.splitlines() if line.strip()]
            if lines:
                title = " ".join(lines[:2])[:200]
            elif fallback_title:
                title = fallback_title[:200]
            else:
                title = "PDF Document"

        # 본문 텍스트 내 URL 정규식 추출
        for m in _URL_RE.finditer(full_text):
            link = m.group(0).rstrip(".,;)")
            if link not in seen_links:
                seen_links.add(link)
                links.append(link)
                if len(links) >= 500:
                    break

        flaw_info = detect_pdf_encoding_flaws(full_text, page_count=len(pages_text), image_count=0)

        return PdfExtractResult(
            title,
            full_text,
            _drop_url_fragments(links)[:500],
            anchors,
            None,
            [],
            biblio={},
            parser_requested="pypdf",
            parser_used="pypdf",
            parser_fallback=False,
            parser_fallback_reason=None,
            encoding_flaw_detected=flaw_info["has_flaw"],
            encoding_flaws=flaw_info["reasons"],
            is_scanned=flaw_info["is_scanned"],
            encoding_flaw_details=flaw_info["details"],
            pdf_metadata=pdf_meta,
        )
    except Exception as e:  # noqa: BLE001
        return PdfExtractResult(None, "", [], {}, f"PDF extraction failed: {e}", [], {})


def extract_pdf_stream(
    stream: BinaryIO,
    url: str | None = None,
    fallback_title: str | None = None,
    engine: str | None = None,
) -> PdfExtractResult:
    """(title, text, links, anchors, error, images) 6개 튜플 호환 객체(biblio 속성 및 인코딩 결함 정보 포함).

    기본 엔진 pypdfium2의 고속 추출을 적용하며, 파서 런타임 실패 시 pypdf로 안전 자동 폴백한다.
    """
    raw_engine = (engine or "pypdfium2").lower().strip()
    selected_engine = "pypdfium2" if raw_engine in ("default", "pypdfium2") else raw_engine
    from ...extract.provider import emit_progress

    emit_progress(f"PDF 텍스트 추출 중 ({raw_engine})…")

    try:
        data = stream.read() if hasattr(stream, "read") else bytes(stream)
    except Exception:
        data = b""

    # 1. pypdf 명시 요청 모드 (폴백 없이 pypdf 결과 반환)
    if selected_engine == "pypdf":
        res = extract_pdf_stream_pypdf(io.BytesIO(data), url=url, fallback_title=fallback_title)
        res.parser_requested = "pypdf"
        res.parser_used = "pypdf"
        res.parser_fallback = False
        return res

    # 2. pypdfium2 (기본 'default' 모드)
    res = extract_pdf_stream_pypdfium2(io.BytesIO(data), url=url, fallback_title=fallback_title)

    # 런타임 오류 시 pypdf 폴백 (안전 상한 초과 시에는 재파싱 없이 즉시 실패)
    if res.error and not res.error.startswith(("encrypted", "PDF extracted text exceeds safety limit")):
        logger.warning("pypdfium2 extraction failed: %s. Falling back to pypdf.", res.error)
        pypdf_res = extract_pdf_stream_pypdf(io.BytesIO(data), url=url, fallback_title=fallback_title)
        pypdf_res.parser_requested = selected_engine
        pypdf_res.parser_used = "pypdf"
        pypdf_res.parser_fallback = True
        pypdf_res.parser_fallback_reason = f"pypdfium2 런타임 오류: {res.error}"
        return pypdf_res

    res.parser_requested = selected_engine
    res.parser_used = "pypdfium2"
    return res


def extract_pdf_bytes(
    data: bytes,
    url: str | None = None,
    fallback_title: str | None = None,
    engine: str | None = None,
) -> PdfExtractResult:
    return extract_pdf_stream(io.BytesIO(data), url=url, fallback_title=fallback_title, engine=engine)


