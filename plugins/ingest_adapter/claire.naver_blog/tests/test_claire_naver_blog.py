"""Tests of claire.naver_blog. They never use the network."""

from pathlib import Path

import httpx
import pytest

from claire.plugin_sdk.testing import load_plugin

FOLDER = Path(__file__).resolve().parents[1]
FIXTURES = FOLDER / "tests" / "fixtures"


def _fetch(monkeypatch, url: str, html: str, *, status: int = 200):
    seen_urls: list[str] = []
    plugin = load_plugin(FOLDER)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(status, text=html, headers={"content-type": "text/html; charset=utf-8"})

    plugin.mock_network(monkeypatch, handler)
    result = plugin.entry("naver_blog").cls.try_fetch(url)
    return result, seen_urls


def test_registers_one_web_adapter():
    plugin = load_plugin(FOLDER)
    assert [e.name for e in plugin.context.entries] == ["naver_blog"]


def test_try_fetch_parses_smarteditor_one_fixture(monkeypatch):
    html = (FIXTURES / "se_one.html").read_text(encoding="utf-8")
    result, seen_urls = _fetch(monkeypatch, "https://blog.naver.com/myblog/223456789012", html)

    assert seen_urls == ["https://m.blog.naver.com/myblog/223456789012"]
    assert result is not None
    assert result.title == "스마트에디터 ONE 테스트 포스트"
    assert "\u200b" not in result.text
    assert "개발 노트 · 글 홍길동 · 2025. 10. 15. 14:30" in result.text
    assert "첫번째 문단입니다." in result.text
    assert "두번째 문단입니다." in result.text
    assert "첫번째 문단입니다." in result.text and "\n\n" in result.text
    assert "SCRIPT_NOISE_MARKER" not in result.text
    assert "BUTTON_NOISE_MARKER" not in result.text
    assert "LIKE_NOISE_MARKER" not in result.text

    # Content table is preserved as an AsciiDoc table.
    assert "|===" in result.text
    assert "정적 추출" in result.text
    assert "185ms" in result.text

    # Link card preserves href, title, and summary.
    assert "https://example.org/reference" in result.links
    assert result.anchors["https://example.org/reference"] == "참고 문서 제목"
    assert "스마트에디터 링크 카드 요약 설명입니다." in result.text

    # Image URLs are promoted over w80_blur placeholders and captions are preserved.
    assert all("w80_blur" not in img["url"] for img in result.images)
    assert {
        "url": "https://postfiles.pstatic.net/MjAyNTEw/sample/photo1.jpg?type=w966",
        "alt": "아키텍처 다이어그램",
        "caption": "그림 1. 시스템 구성도 설명",
    } in result.images
    assert {
        "url": "https://postfiles.pstatic.net/MjAyNTEw/sample/photo2.jpg?type=w966",
        "alt": "성능 그래프",
        "caption": "그림 2. 응답 시간 측정 결과",
    } in result.images


def test_try_fetch_parses_smarteditor_two_fixture(monkeypatch):
    html = (FIXTURES / "se_2_0.html").read_text(encoding="utf-8")
    result, seen_urls = _fetch(monkeypatch, "https://m.blog.naver.com/oldblog/123456", html)

    assert seen_urls == ["https://m.blog.naver.com/oldblog/123456"]
    assert result is not None
    assert result.title == "스마트에디터 2.0 아카이브 포스트"
    assert "\u200b" not in result.text
    assert "예전 글 · 글 작성자A · 2019. 04. 02." in result.text
    assert "구버전 스마트에디터 2.0 본문 영역의 첫 번째 문단입니다." in result.text
    assert "마지막 문장입니다." in result.text
    assert all("w80_blur" not in img["url"] for img in result.images)
    assert any(img["url"] == "https://postfiles.pstatic.net/legacy/diagram.jpg?type=w740" for img in result.images)


def test_try_fetch_parses_smarteditor_three_fixture(monkeypatch):
    html = (FIXTURES / "se_3_0.html").read_text(encoding="utf-8")
    result, _seen_urls = _fetch(monkeypatch, "https://blog.naver.com/se3blog/987654", html)

    assert result is not None
    assert result.title == "스마트에디터 3.0 테스트 포스트"
    assert "\u200b" not in result.text
    assert "스마트에디터 3.0 문서 뷰어에서 추출된 첫 번째 문단입니다." in result.text
    assert "두 번째 컴포넌트 래퍼의 문단입니다." in result.text


@pytest.mark.parametrize(
    "url",
    [
        "https://blog.naver.com/PostView.naver?blogId=myblog&logNo=223456789012&redirect=Dlog",
        "https://m.blog.naver.com/PostView.nhn?blogId=myblog&logNo=223456789012",
        "https://blog.naver.com/myblog?Redirect=Log&logNo=223456789012",
    ],
)
def test_url_normalization_fetches_mobile_post_url(monkeypatch, url):
    html = (FIXTURES / "se_one.html").read_text(encoding="utf-8")
    result, seen_urls = _fetch(monkeypatch, url, html)

    assert result is not None
    assert seen_urls == ["https://m.blog.naver.com/myblog/223456789012"]


@pytest.mark.parametrize(
    "url",
    [
        "https://blog.naver.com/myblog",
        "https://m.blog.naver.com/myblog/",
        "https://blog.naver.com/PostList.naver?blogId=myblog&categoryNo=3",
        "https://blog.naver.com/PostView.naver?blogId=myblog",
        "https://blog.naver.com/myblog/notanumber",
        "https://example.com/myblog/223456789012",
    ],
)
def test_non_post_urls_return_none_without_fetching(monkeypatch, url):
    result, seen_urls = _fetch(monkeypatch, url, "<html></html>")

    assert result is None
    assert seen_urls == []


def test_http_error_or_empty_body_returns_none(monkeypatch):
    result, _ = _fetch(monkeypatch, "https://blog.naver.com/myblog/12345", "<html></html>", status=404)
    assert result is None

    result, _ = _fetch(monkeypatch, "https://blog.naver.com/myblog/12345", "   ", status=200)
    assert result is None
