"""Tests of claire.arte. They never use the network."""

import json
from pathlib import Path

import httpx

from claire.plugin_sdk.testing import load_plugin

FOLDER = Path(__file__).resolve().parents[1]

_FRAME = "<section class='pop-wrap pop-report'>신고하기 신고사유 선택 메달 및 별점 운영 정책 " + "아르떼는 평가 시스템을 운영합니다. " * 40 + "</section>"
_BODY = "<blockquote>" + "오토 바그너는 빈 분리파의 스승이다. " * 20 + '</blockquote><br /><img src="https://img.example.com/photo/a.jpg" width="1200" height="800" /><br />끝 문장이다.'


def _page(data: dict) -> str:
    next_data = json.dumps({"props": {"pageProps": {"data": {"data": data}}}, "page": "/art/review/[reviewType]/[id]"}, ensure_ascii=False).replace("<", "\\u003c")
    return f'<html><head><title>arte : ART 보다</title><meta property="og:title" content="frame title"/></head><body><div id="__next">{_FRAME}</div><script id="__NEXT_DATA__" type="application/json">{next_data}</script></body></html>'


def _fetch(monkeypatch, html: str, status: int = 200):
    plugin = load_plugin(FOLDER)
    plugin.mock_network(monkeypatch, lambda request: httpx.Response(status, text=html, headers={"content-type": "text/html; charset=utf-8"}))
    return plugin.entry("arte").cls.try_fetch("https://www.arte.co.kr/art/review/article/1")


def test_registers_one_web_adapter():
    plugin = load_plugin(FOLDER)
    assert [e.name for e in plugin.context.entries] == ["arte"]


def test_try_fetch_reads_a_review_from_the_page_data(monkeypatch):
    review = {"id": 1, "review_type_name": "arte", "user_name": "김보라", "article_date": "2025-10-13", "title": "빈의 건축 이야기", "sub_title": "[건축투어]\n①120년 &#x27;유산&#x27;", "contents": _BODY, "thumbnail": "https://img.example.com/photo/thumb.jpg", "perf_title": "거미여인의 키스", "genre": "연극"}
    data = {"review": review, "keywords": [{"id": 1, "keyword": "오토 바그너"}, {"id": 2, "keyword": "건축"}], "caption_list": [{"image_url": "https://img.example.com/photo/a.jpg", "caption_content": "우정저축은행 전경"}]}

    result = _fetch(monkeypatch, _page(data))

    assert result is not None
    assert result.title == "빈의 건축 이야기"
    lines = result.text.splitlines()
    assert lines[:3] == ["[건축투어] ①120년 '유산'", "arte 리뷰 · 글 김보라 · 2025-10-13", "대상 작품: 거미여인의 키스 (연극)"]
    assert "오토 바그너는 빈 분리파의 스승이다." in result.text
    assert "끝 문장이다." in result.text
    assert lines[-1] == "키워드: 오토 바그너, 건축"
    assert "신고하기" not in result.text and "평가 시스템" not in result.text
    assert {"url": "https://img.example.com/photo/a.jpg", "alt": "", "caption": "우정저축은행 전경"} in result.images


def test_try_fetch_reads_the_other_page_kinds(monkeypatch):
    for key in ("article", "news"):
        result = _fetch(monkeypatch, _page({key: {"id": 2, "title": "다른 글", "content": _BODY, "reg_date": "2023.10.09"}}))
        assert result is not None and result.title == "다른 글"
        assert result.text.splitlines()[0] == "2023.10.09"


def test_try_fetch_gives_none_for_a_page_without_an_item(monkeypatch):
    assert _fetch(monkeypatch, _page({"list": [{"title": "목록", "content": _BODY}]})) is None
    assert _fetch(monkeypatch, "<html><body>Server Error</body></html>", status=500) is None
    assert _fetch(monkeypatch, "<html><body>no page data</body></html>") is None
