"""Tests of claire.kotra. They never use the network."""

from __future__ import annotations

import socket
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from claire.core.config import Settings
from claire.ingest.fetchers.base import FetchError
from claire.ingest.service import IngestService
from claire.plugin_sdk.testing import load_plugin
from claire.store import db as dbm

FOLDER = Path(__file__).resolve().parents[1]

REPORT_URL = (
    "https://dream.kotra.or.kr/kotranews/cms/indReport/actionIndReportDetail.do"
    "?pageNo=1&pagePerCnt=16&MENU_ID=280&CONTENTS_NO=1&pRptNo=14348&pHotClipTyName=DEEP"
    "&pStartDt=&pEndDt=&sSearchVal=&pRegnCd=&pNatCd=&pIdstrCate=&pNttCtgrySn=#;"
)
BOARD_URL = (
    "https://dream.kotra.or.kr/kotranews/cms/news/actionKotraBoardDetail.do"
    "?SITE_NO=3&MENU_ID=290&CONTENTS_NO=1&bbsGbn=464&bbsSn=464&pNttSn=245877"
)
SHORT_URL = "https://dream.kotra.or.kr/dream/kotra/actionKotraShortUrl/6PdGEeXvuU67.do"


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_test_pdf(lines: list[str], *, title: str | None = None, author: str | None = None) -> bytes:
    """Build a minimal valid PDF containing ASCII text lines and optional Info metadata."""
    stream_lines = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
    for i, line in enumerate(lines):
        escaped = _pdf_escape(line)
        if i == 0:
            stream_lines.append(f"({escaped}) Tj")
        else:
            stream_lines.append(f"T* ({escaped}) Tj")
    stream_lines.append("ET")
    content = "\n".join(stream_lines).encode("latin-1")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        f"4 0 obj\n<< /Length {len(content)} >>\nstream\n".encode("latin-1") + content + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]

    info_parts: list[str] = []
    if title:
        info_parts.append(f"/Title ({_pdf_escape(title)})")
    if author:
        info_parts.append(f"/Author ({_pdf_escape(author)})")
    info_ref = ""
    if info_parts:
        objects.append(f"6 0 obj\n<< {' '.join(info_parts)} >>\nendobj\n".encode("latin-1"))
        info_ref = " /Info 6 0 R"

    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R{info_ref} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return bytes(buf)


def _report_html(
    *,
    title: str = "US AI Power Demand &#039;Nuclear &amp; SMR&#039; Market Report",
    published_at: str = "2026-12-18",
    include_pdf: bool = True,
    summary_text: str = "Short 1-page summary only.",
    rpt_no: str = "14348",
    atfilesn: str = "89567",
) -> str:
    attach_block = ""
    if include_pdf:
        attach_block = f"""
        <li>
          <b class="tit">첨부파일</b>
          <div style="display:flex;">
            <a href="#;" class="file_pdf btn_fileDown btnPdf"
               title="report_26_119.pdf"
               data-atfilesn="{atfilesn}"
               data-filename="report_26_119.pdf"
               data-fileExt="pdf"
               onclick="fn_fileDown(this);">report_26_119.pdf</a>
            <div class="btnGrp">
              <a href="#;" class="btnC_s btnPdf"
                 title="PDF파일 미리보기"
                 data-atfilesn="{atfilesn}"
                 data-filename="report_26_119.pdf"
                 data-fileExt="pdf"
                 onclick="fn_filePreview(this);"><span>전문보기</span></a>
            </div>
          </div>
        </li>
        """
    return f"""<!DOCTYPE html>
    <html lang="ko">
    <head>
      <title>전체 - KOTRA 해외시장뉴스|해외경제정보드림</title>
      <meta property="og:title" content="전체 - KOTRA 해외시장뉴스|해외경제정보드림" />
      <meta property="title" content="{title}" />
    </head>
    <body>
      <nav>사이트맵 뉴스 상품·산업 국가·지역정보 보고서 로그인</nav>
      <form id="sendForm" method="post">
        <input type="hidden" name="pRptNo" value="{rpt_no}" />
      </form>
      <form id="colctForm" method="post">
        <input type="hidden" name="pRptNm" value="fallback hidden title" />
      </form>
      <div class="board_area">
        <div class="lineList_v typeReportView">
          <dl>
            <dt>
              <div class="txtL"><strong>DOM Title Should Not Override Meta</strong></div>
              <div class="reportInfo">
                <ul class="list_dotBlack">
                  <li><b class="tit">총서번호</b> 26-119</li>
                  <li><b class="tit">발간일</b> {published_at}</li>
                  <li><b class="tit">게재일</b> 2026-12-19</li>
                  {attach_block}
                </ul>
              </div>
            </dt>
            <dd>
              <div class="view_txt">
                <div class="viewDataWrap">
                  <p>{summary_text}</p>
                </div>
                <p class="txt_copyRightHolder">&lt;저작권자 : ⓒ KOTRA&gt;</p>
              </div>
            </dd>
          </dl>
        </div>
        <div class="moreVideoArea">
          <a href="#;" class="file_pdf" data-atfilesn="99999" data-filename="related_ignore.pdf" data-fileExt="pdf" onclick="fn_fileDown(this);">related_ignore.pdf</a>
        </div>
      </div>
    </body>
    </html>"""


def _board_html(
    *,
    title: str = "[2026.12.18.] Middle East Weekly Report",
    body_html: str = '<p><img src="https://dream.kotra.or.kr/attach/namo/images/sample.jpg" alt="" /></p>',
    include_pdf: bool = True,
    ntt_sn: str = "245877",
    atfilesn: str = "121953",
    date_text: str = "2026.12.18",
) -> str:
    file_block = ""
    if include_pdf:
        file_block = f"""
        <div class="fileArea fileTr">
          <ul>
            <li>
              <a href="#;" class="file_pdf"
                 data-atfilesn="{atfilesn}"
                 data-filename="weekly_report.pdf"
                 data-filesize="343279"
                 onclick="fn_fileDown(this);">weekly_report.pdf</a>
              <div class="btnGrp">
                <a href="#;" class="btnC_s btn_pdf_priview"
                   data-atfilesn="{atfilesn}"
                   onclick="fn_filePreview(this);"><span>미리보기</span></a>
              </div>
            </li>
          </ul>
        </div>
        """
    return f"""<!DOCTYPE html>
    <html lang="ko">
    <head>
      <title>전체 - KOTRA 해외시장뉴스|해외경제정보드림</title>
      <meta property="title" content="{title}" />
    </head>
    <body>
      <nav>메뉴 로그인 사이트맵</nav>
      <form id="sendForm" method="post">
        <input type="hidden" name="pNttSn" value="{ntt_sn}" />
      </form>
      <div class="board_area">
        <dl>
          <dt>
            <div class="txtL"><strong>{title}</strong></div>
            <span class="date">{date_text}</span>
          </dt>
          <dd>
            {file_block}
            <div class="view_txt">
              <div class="viewDataWrap">{body_html}</div>
              <p class="txt_copyRightHolder">&lt;저작권자 : ⓒ KOTRA&gt;</p>
            </div>
            <div class="add_openNoti"><p>공공누리 제4유형 안내</p></div>
          </dd>
        </dl>
      </div>
    </body>
    </html>"""


def test_registers_one_fetcher_and_can_handle_without_network(monkeypatch):
    def _blocked(*args, **kwargs):
        raise AssertionError("can_handle must not use the network")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)

    plugin = load_plugin(FOLDER)
    assert [e.name for e in plugin.context.entries] == ["kotra"]
    fetcher = plugin.entry("kotra").cls

    assert fetcher.can_handle(REPORT_URL) is True
    assert fetcher.can_handle(BOARD_URL) is True
    assert fetcher.can_handle(SHORT_URL) is True
    assert fetcher.can_handle("https://dream.kotra.or.kr/kotranews/cms/news/actionKotraBoardDownDetail.do?pNttSn=1") is True
    assert fetcher.can_handle("https://dream.kotra.or.kr/kotranews/cms/com/index.do?MENU_ID=280") is False
    assert fetcher.can_handle("https://dream.kotra.or.kr/ajaxa/fileCpnt/fileDown.do?gbn=e02&pAtFileSn=89567") is False
    assert fetcher.can_handle("https://dream.kotra.or.kr/attach/202612/sample.pdf") is False
    assert fetcher.can_handle("https://example.com/kotranews/cms/indReport/actionIndReportDetail.do?pRptNo=1") is False
    assert fetcher.can_handle("https://example.com/dream/kotra/actionKotraShortUrl/6PdGEeXvuU67.do") is False


def test_ind_report_extracts_attached_pdf_and_deduplicates_preview(monkeypatch):
    pdf_bytes = _build_test_pdf(
        [
            "Chapter 1 AI Data Center Power Demand and Nuclear Revival",
            "Lawrence Berkeley National Laboratory estimates US data center load rises sharply by 2030.",
            "Chapter 2 Project Power builds eight large nuclear reactors in the United States.",
        ],
        title="PDF Internal Title",
        author="KOTRA Silicon Valley",
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if request.url.path.endswith("/fileDown.do"):
            qs = parse_qs(urlsplit(str(request.url)).query)
            assert qs["gbn"] == ["e02"]
            assert qs["pAtFileSn"] == ["89567"]
            assert qs["pRptNo"] == ["14348"]
            assert qs["pFrontYn"] == ["Y"]
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    doc = plugin.entry("kotra").cls.fetch(REPORT_URL, full_content=True)

    assert len([u for u in requested if "fileDown.do" in u]) == 1
    assert not any("99999" in u for u in requested)
    assert doc.source_type == "pdf"
    assert doc.title == "US AI Power Demand 'Nuclear & SMR' Market Report"
    assert doc.published_at == "2026-12-18"
    assert doc.author == "KOTRA Silicon Valley"
    assert "Chapter 1 AI Data Center Power Demand" in doc.raw_text
    assert "Project Power builds eight large nuclear reactors" in doc.raw_text
    assert "Short 1-page summary only." not in doc.raw_text
    assert doc.meta["fetch_via"] == "kotra"
    assert doc.meta["kotra_page_kind"] == "ind_report"
    assert doc.meta["pdf_parser_used"] == "pypdfium2"
    assert len(doc.meta["kotra_attachments"]) == 1
    assert doc.meta["kotra_attachments"][0]["atfilesn"] == "89567"
    assert "#" not in (doc.canonical_url or "")


def test_ind_report_falls_back_to_pdf_viewer_popup(monkeypatch):
    pdf_bytes = _build_test_pdf(["Viewer fallback PDF body content for nuclear supply chain."])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if path.endswith("/fileDown.do"):
            return httpx.Response(200, text="<html><body>temporary error</body></html>", headers={"content-type": "text/html; charset=utf-8"})
        if path.endswith("/actionPdfViewerPop.do"):
            return httpx.Response(
                200,
                text='<html><body><input type="hidden" id="FILE_URL" value="/attach/202612/1797581150649_1_0.pdf"/></body></html>',
                headers={"content-type": "text/html; charset=utf-8"},
            )
        if path == "/attach/202612/1797581150649_1_0.pdf":
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/pdf"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    doc = plugin.entry("kotra").cls.fetch(REPORT_URL, full_content=True)

    assert doc.source_type == "pdf"
    assert "Viewer fallback PDF body content" in doc.raw_text


def test_declared_pdf_failure_raises_fetch_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(summary_text="A" * 1000), headers={"content-type": "text/html; charset=utf-8"})
        return httpx.Response(200, text="<html><body>not a pdf</body></html>", headers={"content-type": "text/html; charset=utf-8"})

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)

    with pytest.raises(FetchError, match="response is not a PDF"):
        plugin.entry("kotra").cls.fetch(REPORT_URL, full_content=True)


def test_board_detail_pdf_modes(monkeypatch):
    pdf_bytes = _build_test_pdf(["Middle East logistics update from attached weekly PDF."])

    def _make_handler(body_html: str, *, include_pdf: bool = True):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/actionKotraBoardDetail.do"):
                return httpx.Response(
                    200,
                    text=_board_html(body_html=body_html, include_pdf=include_pdf),
                    headers={"content-type": "text/html; charset=utf-8"},
                )
            if request.url.path.endswith("/fileDown.do"):
                qs = parse_qs(urlsplit(str(request.url)).query)
                assert qs["gbn"] == ["n01"]
                assert qs["nttSn"] == ["245877"]
                assert qs["atFileSn"] == ["121953"]
                return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
            return httpx.Response(404)

        return handler

    plugin = load_plugin(FOLDER)

    # 1) Image-only HTML + PDF -> PDF text only
    plugin.mock_network(monkeypatch, _make_handler('<p><img src="https://dream.kotra.or.kr/attach/a.jpg"/></p>'))
    doc_img = plugin.entry("kotra").cls.fetch(BOARD_URL, full_content=True)
    assert doc_img.source_type == "pdf"
    assert doc_img.published_at == "2026-12-18"
    assert "Middle East logistics update" in doc_img.raw_text
    assert "== 첨부 PDF:" not in doc_img.raw_text

    # 2) Rich HTML (>= 300 chars) + PDF -> combines HTML body and PDF text
    long_body = "<p>" + ("Oil prices and shipping lane conditions remain volatile this week. " * 8) + "</p>"
    plugin.mock_network(monkeypatch, _make_handler(long_body))
    doc_both = plugin.entry("kotra").cls.fetch(BOARD_URL, full_content=True)
    assert doc_both.source_type == "pdf"
    assert "Oil prices and shipping lane conditions" in doc_both.raw_text
    assert "== 첨부 PDF: weekly_report.pdf" in doc_both.raw_text
    assert "Middle East logistics update" in doc_both.raw_text
    assert "공공누리" not in doc_both.raw_text

    # 3) Text-only HTML without PDF -> source_type="web" without nav chrome
    plugin.mock_network(monkeypatch, _make_handler(long_body, include_pdf=False))
    doc_web = plugin.entry("kotra").cls.fetch(BOARD_URL, full_content=True)
    assert doc_web.source_type == "web"
    assert "Oil prices and shipping lane conditions" in doc_web.raw_text
    assert "메뉴 로그인 사이트맵" not in doc_web.raw_text
    assert "공공누리" not in doc_web.raw_text


def test_ind_report_without_pdf_falls_back_to_clean_html(monkeypatch):
    summary = "This report has no PDF attachment and contains detailed analysis text. " * 10

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=_report_html(include_pdf=False, summary_text=summary),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    doc = plugin.entry("kotra").cls.fetch(REPORT_URL, full_content=True)

    assert doc.source_type == "web"
    assert "detailed analysis text" in doc.raw_text
    assert "사이트맵 뉴스" not in doc.raw_text
    assert "저작권자" not in doc.raw_text


def test_e2e_kotra_report_pdf_ingestion(tmp_path: Path, monkeypatch):
    """E2E test: router -> claire.kotra -> PDF download & extraction -> SQLite persistence."""
    pdf_bytes = _build_test_pdf(
        [
            "Global Market Report 26-119",
            "US AI power demand drives nuclear reactor and SMR supply chain expansion.",
            "Doosan Enerbility, HD Hyundai Heavy Industries, and Samshin participate in US projects.",
        ],
        title="Global Market Report 26-119",
        author="KOTRA",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if request.url.path.endswith("/fileDown.do"):
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.install(monkeypatch)
    plugin.mock_network(monkeypatch, handler)

    db_file = tmp_path / "claire_e2e_kotra.db"
    settings = Settings(db_path=str(db_file), provider="mock")
    service = IngestService(settings=settings)
    report = service.ingest(REPORT_URL, source="e2e-kotra-test")

    assert report.error is None
    assert report.document_id is not None
    assert report.source_type == "pdf"
    assert report.pdf_parser_used == "pypdfium2"

    conn = dbm.connect(str(db_file))
    try:
        doc = dbm.get_document(conn, report.document_id, kb_id=dbm.ANY_KB)
        assert doc is not None
        assert doc.source_type == "pdf"
        assert doc.title == "US AI Power Demand 'Nuclear & SMR' Market Report"
        assert doc.published_at == "2026-12-18"
        assert "Doosan Enerbility, HD Hyundai Heavy Industries, and Samshin" in doc.raw_text
        assert "Short 1-page summary only." not in doc.raw_text
        assert doc.meta.get("fetch_via") == "kotra"
        assert "#" not in (doc.canonical_url or "")
        assert "pStartDt=" not in (doc.canonical_url or "")
    finally:
        conn.close()


def test_short_url_redirects_to_ind_report_pdf(monkeypatch):
    target_url = REPORT_URL.removesuffix("#;")
    pdf_bytes = _build_test_pdf(
        [
            "Short URL Report PDF",
            "Full 62-page report content extracted via short URL redirect.",
        ],
        title="Short URL PDF Title",
        author="KOTRA Silicon Valley",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dream/kotra/actionKotraShortUrl/6PdGEeXvuU67.do":
            return httpx.Response(302, headers={"location": target_url})
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if request.url.path.endswith("/fileDown.do"):
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    doc = plugin.entry("kotra").cls.fetch(SHORT_URL, full_content=True)

    assert doc.source_type == "pdf"
    assert doc.url == target_url
    assert doc.title == "US AI Power Demand 'Nuclear & SMR' Market Report"
    assert doc.published_at == "2026-12-18"
    assert "Full 62-page report content extracted via short URL redirect." in doc.raw_text
    assert doc.meta["short_url"] == SHORT_URL
    assert doc.meta["fetch_via"] == "kotra"
    assert doc.meta["kotra_page_kind"] == "ind_report"
    assert "actionIndReportDetail.do" in (doc.canonical_url or "")


def test_short_url_js_redirect_extracts_pdf(monkeypatch):
    target_url = REPORT_URL.removesuffix("#;")
    pdf_bytes = _build_test_pdf(["PDF content resolved from JS redirect short URL."])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dream/kotra/actionKotraShortUrl/6PdGEeXvuU67.do":
            return httpx.Response(
                200,
                text=f"<html><script>location.href='{target_url}';</script></html>",
                headers={"content-type": "text/html; charset=utf-8"},
            )
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if request.url.path.endswith("/fileDown.do"):
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    doc = plugin.entry("kotra").cls.fetch(SHORT_URL, full_content=True)

    assert doc.source_type == "pdf"
    assert doc.meta["short_url"] == SHORT_URL
    assert "PDF content resolved from JS redirect short URL." in doc.raw_text


def test_short_url_non_detail_target_uses_reroute(monkeypatch):
    external_url = "https://other.example.org/report.pdf"
    seen: list[tuple[str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": external_url})

    def fake_reroute(url: str, *, full_content: bool = False):
        seen.append((url, full_content))
        return "rerouted"

    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, handler)
    monkeypatch.setattr(plugin.module("adapter"), "reroute", fake_reroute)

    result = plugin.entry("kotra").cls.fetch(SHORT_URL, full_content=True)
    assert result == "rerouted"
    assert seen == [(external_url, True)]


def test_short_url_errors_raise_fetch_error(monkeypatch):
    plugin = load_plugin(FOLDER)

    plugin.mock_network(monkeypatch, lambda request: httpx.Response(404))
    with pytest.raises(FetchError, match="HTTP 404"):
        plugin.entry("kotra").cls.fetch(SHORT_URL, full_content=True)

    plugin.mock_network(
        monkeypatch,
        lambda request: httpx.Response(200, text="<html><body>no redirect</body></html>", headers={"content-type": "text/html; charset=utf-8"}),
    )
    with pytest.raises(FetchError, match="did not redirect"):
        plugin.entry("kotra").cls.fetch(SHORT_URL, full_content=True)


def test_e2e_kotra_short_url_pdf_ingestion(tmp_path: Path, monkeypatch):
    """E2E test: short URL -> claire.kotra -> detail + PDF -> single deduplicated SQLite document."""
    target_url = REPORT_URL.removesuffix("#;")
    pdf_bytes = _build_test_pdf(
        [
            "Global Market Report 26-119",
            "US AI power demand drives nuclear reactor and SMR supply chain expansion.",
            "Short URL and full report URL must converge into one PDF document.",
        ],
        title="Global Market Report 26-119",
        author="KOTRA",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/dream/kotra/actionKotraShortUrl/6PdGEeXvuU67.do":
            return httpx.Response(302, headers={"location": target_url})
        if request.url.path.endswith("/actionIndReportDetail.do"):
            return httpx.Response(200, text=_report_html(), headers={"content-type": "text/html; charset=utf-8"})
        if request.url.path.endswith("/fileDown.do"):
            return httpx.Response(200, content=pdf_bytes, headers={"content-type": "application/download; utf-8"})
        return httpx.Response(404)

    plugin = load_plugin(FOLDER)
    plugin.install(monkeypatch)
    plugin.mock_network(monkeypatch, handler)

    db_file = tmp_path / "claire_e2e_kotra_short.db"
    settings = Settings(db_path=str(db_file), provider="mock")
    service = IngestService(settings=settings)

    report = service.ingest(SHORT_URL, source="e2e-kotra-short-test")
    assert report.error is None
    assert report.document_id is not None
    assert report.source_type == "pdf"
    assert report.pdf_parser_used == "pypdfium2"

    report_dup = service.ingest(REPORT_URL, source="e2e-kotra-short-dup")
    assert report_dup.error is None
    assert report_dup.duplicate is True
    assert report_dup.document_id == report.document_id

    conn = dbm.connect(str(db_file))
    try:
        rows = conn.execute("SELECT COUNT(*) FROM documents").fetchone()
        assert rows[0] == 1
        doc = dbm.get_document(conn, report.document_id, kb_id=dbm.ANY_KB)
        assert doc is not None
        assert doc.source_type == "pdf"
        assert doc.title == "US AI Power Demand 'Nuclear & SMR' Market Report"
        assert doc.published_at == "2026-12-18"
        assert "Short URL and full report URL must converge into one PDF document." in doc.raw_text
        assert "Short 1-page summary only." not in doc.raw_text
        assert doc.meta.get("short_url") == SHORT_URL
        assert doc.meta.get("fetch_via") == "kotra"
        assert "actionIndReportDetail.do" in (doc.canonical_url or "")
    finally:
        conn.close()
