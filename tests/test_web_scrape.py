"""웹 fetcher fallback 체인 + thin-guard (네트워크 없이). Discourse 어댑터 자체는 project plugin claire.discourse의 시험."""

from __future__ import annotations

import pytest

from claire.ingest.fetchers import web
from claire.ingest.fetchers.base import FetchError

# --- fetch_web fallback 체인 + thin-guard ---

def _fake_adapter(name, result):
    """A web adapter that gives ``result`` = (title, text, links[, anchors, images]) or None."""
    from claire.ingest.fetchers.base import BaseWebAdapter, WebAdapterResult

    class _Adapter(BaseWebAdapter):
        @classmethod
        def name(cls):
            return name

        @classmethod
        def try_fetch(cls, url, **kwargs):
            if result is None:
                return None
            title, text, links, *rest = result
            return WebAdapterResult(title=title, text=text, links=links, anchors=rest[0] if rest else {}, images=rest[1] if len(rest) > 1 else [])

    return _Adapter


def _patch_chain(monkeypatch, *, static=("T", "", [], {}, None, None, []),
                 law=None, discourse=None, scrapling=(None, "", [], {}, []),
                 cdp=(None, "", [], {}, [])):
    """The web chain with fake adapter entries: a site adapter for law.go.kr (priority 20) and a general adapter "discourse" (priority 30)."""
    from claire.ingest.registry import Entry, registry

    monkeypatch.setattr(web, "_fetch_static", lambda url: static)
    monkeypatch.setattr(web, "_fetch_scrapling", lambda url: scrapling)
    monkeypatch.setattr(web, "_fetch_cdp", lambda url: cdp)
    entries = [
        Entry("web_adapter", "law", 20, ("law.go.kr", "*.law.go.kr"), _fake_adapter("law", law), "claire.law_go_kr"),
        Entry("web_adapter", "discourse", 30, ("*",), _fake_adapter("discourse", discourse), "claire.discourse"),
    ]
    monkeypatch.setattr(registry, "_core", [])
    monkeypatch.setattr(registry, "_plugin_entries_fn", lambda: entries)


def test_static_rich_used_directly(monkeypatch):
    body = "x" * 500
    _patch_chain(monkeypatch, static=("Title", body, ["https://a"], {}, None, None, []))
    doc = web.fetch_web("https://example.com/post")
    assert doc.title == "Title"
    assert len(doc.raw_text) == 500
    assert doc.meta["fetch_via"] == "static"


def test_canonical_uses_effective_url(monkeypatch):
    """dedup 핵심: 서버 redirect 이후 도달 URL(resp.url)로 canonical 을 잡는다.

    입력은 추적파라미터·www 가 붙은 형태지만 effective 가 깨끗한 정규형이면
    그쪽으로 수렴 → 다른 입구로 들어온 같은 글이 같은 canonical 을 얻는다.
    """
    body = "x" * 500
    eff = "https://example.com/real-article"
    _patch_chain(monkeypatch, static=("T", body, [], {}, None, eff, []))
    doc = web.fetch_web("https://www.example.com/r?utm_source=tw&fbclid=123")
    assert doc.canonical_url == "https://example.com/real-article"
    assert doc.meta["effective_url"] == eff


def test_canonical_falls_back_to_input_when_no_effective(monkeypatch):
    """static 이 effective 를 못 주면(scrapling 으로 본문 확보 등) 입력 url 로 폴백."""
    rich = "y" * 400
    _patch_chain(monkeypatch,
                 static=(None, "", [], {}, "http 403", None, []),
                 scrapling=("스텔스 제목", rich, [], {}, []))
    doc = web.fetch_web("https://openai.com/index/foo/")
    assert doc.meta["fetch_via"] == "scrapling"
    # 입력 url 폴백이되 canonicalize 는 적용(끝슬래시 제거).
    assert doc.canonical_url == "https://openai.com/index/foo"


def test_law_escalation_when_static_thin(monkeypatch):
    rich = "제1조(목적) 이 법은 인공지능의 발전을 규정한다. " * 30  # >300
    _patch_chain(monkeypatch,
                 static=("인공지능기본법", "짧음", [], {}, None, None, []),
                 law=("인공지능 발전과 신뢰 기반 조성 등에 관한 기본법", rich, ["https://ref.go.kr"], {}, []))
    doc = web.fetch_web("https://www.law.go.kr/법령/인공지능발전과신뢰기반조성등에관한기본법")
    assert doc.meta["fetch_via"] == "law"
    assert doc.title == "인공지능 발전과 신뢰 기반 조성 등에 관한 기본법"
    assert len(doc.raw_text) >= 300
    assert "ref.go.kr" in doc.meta["links"][0]


def test_discourse_escalation_when_static_thin(monkeypatch):
    rich = "본문 " * 200  # >300
    _patch_chain(monkeypatch,
                 static=("제목만", "짧음", [], {}, None, None, []),
                 discourse=("디스코스 제목", rich, ["https://ref"]))
    doc = web.fetch_web("https://discuss.pytorch.kr/t/foo/1")
    assert doc.meta["fetch_via"] == "discourse"
    assert len(doc.raw_text) >= 300
    assert "ref" in doc.meta["links"][0]


def test_cdp_escalation_when_others_thin(monkeypatch):
    rich = "y" * 400
    _patch_chain(monkeypatch,
                 static=("t", "tiny", [], {}, None, None, []),
                 discourse=None,
                 cdp=("cdp title", rich, [], {}, []))
    doc = web.fetch_web("https://js-only.example/app")
    assert doc.meta["fetch_via"] == "cdp"
    assert len(doc.raw_text) == 400


def test_thin_guard_raises_when_all_fail(monkeypatch):
    # static 빈약 + discourse 없음 + cdp 빈 → 실패(제목만 적재 방지)
    _patch_chain(monkeypatch,
                 static=("제목만 있음", "73자정도의짧은본문", [], {}, None, None, []),
                 discourse=None, cdp=(None, "", [], {}, []))
    with pytest.raises(FetchError):
        web.fetch_web("https://discuss.pytorch.kr/t/thin/999")


def test_static_bot_challenge_escalates_to_scrapling(monkeypatch):
    """static 이 300자 이상의 Cloudflare 챌린지 텍스트를 받아와도 가드가 거절하고 scrapling 으로 에스컬레이션."""
    cf_challenge = "Just a moment... Checking your browser before accessing. DDoS protection by Cloudflare. " * 5
    rich_content = "실제 스텔스로 가져온 유익한 본문 콘텐츠입니다. " * 30
    _patch_chain(monkeypatch,
                 static=("Just a moment...", cf_challenge, [], {}, None, None, []),
                 scrapling=("정상 기사 제목", rich_content, [], {}, []))
    doc = web.fetch_web("https://protected-site.example/article")
    assert doc.meta["fetch_via"] == "scrapling"
    assert doc.title == "정상 기사 제목"
    assert "유익한 본문 콘텐츠" in doc.raw_text


def test_content_guard_raises_when_all_fail_challenge(monkeypatch):
    """모든 단계에서 봇 챌린지 또는 차단 페이지가 반환되면 FetchError 로 실패 처리."""
    cf_challenge = "Just a moment... DDoS protection by Cloudflare. " * 10
    _patch_chain(monkeypatch,
                 static=("Just a moment...", cf_challenge, [], {}, None, None, []),
                 discourse=None,
                 scrapling=("Just a moment...", cf_challenge, [], {}, []),
                 cdp=("Just a moment...", cf_challenge, [], {}, []))
    with pytest.raises(FetchError) as exc_info:
        web.fetch_web("https://blocked.example/post")
    assert "blocked: bot_challenge" in str(exc_info.value)


def test_min_content_threshold_separates_measured_data():
    # 측정 근거: 정상 최소 ~1296, 실패 73~111 → 300 이 그 사이
    assert 111 < web.MIN_CONTENT < 1296


# --- 본문 이미지 수집(휴리스틱) ---

def test_extract_images_keeps_content_drops_noise():
    """다이어그램/스크린샷 같은 콘텐츠 이미지는 남기고 로고·아이콘·아바타·1x1 추적픽셀은 거른다."""
    html = (
        '<html><head>'
        '<meta property="og:image" content="https://cdn.example.com/hero.png">'
        '</head><body>'
        '<nav><img src="https://cdn.example.com/logo.svg" alt="logo"></nav>'
        '<article>'
        '<p>본문</p>'
        '<figure><img src="/img/diagram.png" alt="아키텍처 다이어그램">'
        '<figcaption>그림 1. 전체 구조</figcaption></figure>'
        '<img src="https://cdn.example.com/avatar.jpg" alt="user avatar">'
        '<img src="https://t.example.com/pixel.gif" width="1" height="1">'
        '<img src="https://cdn.example.com/icon-share.png" alt="share">'
        '<img src="https://cdn.example.com/screenshot.png" alt="실행 화면" '
        'width="800" height="600">'
        '</article></body></html>'
    )
    _, _, _, _, _, images = web._extract_html(html, base_url="https://example.com/post")
    urls = [im["url"] for im in images]
    # 상대경로는 절대경로화 + 콘텐츠 이미지 보존
    assert "https://example.com/img/diagram.png" in urls
    assert "https://cdn.example.com/screenshot.png" in urls
    assert "https://cdn.example.com/hero.png" in urls          # og:image 대표
    # 잡음 제거
    assert all("logo" not in u for u in urls)        # nav 안(제거) + logo 패턴
    assert all("avatar" not in u for u in urls)
    assert all("pixel" not in u for u in urls)       # 1x1 추적픽셀
    assert all("icon" not in u for u in urls)
    # 캡션/alt 보존(LLM 배치 단서)
    diagram = next(im for im in images if im["url"].endswith("diagram.png"))
    assert diagram["alt"] == "아키텍처 다이어그램"
    assert "전체 구조" in diagram["caption"]


def test_fetch_web_carries_images_into_meta(monkeypatch):
    body = "본문 " * 200
    imgs = [{"url": "https://x/d.png", "alt": "도식", "caption": ""}]
    _patch_chain(monkeypatch, static=("T", body, [], {}, None, None, imgs))
    doc = web.fetch_web("https://example.com/post")
    assert doc.meta["images"] == imgs


def test_fetch_web_delegates_to_fetch_video_on_media_response(monkeypatch):
    from unittest.mock import MagicMock
    from claire.ingest.fetchers.web import FetchStaticResult
    from claire.ontology.base import Document
    import claire.ingest.fetchers.video as videomod

    mock_doc = Document(
        url="https://example.com/api/get-recording?id=123",
        title="Recorded Video",
        raw_text="[영상 자막]\n녹화본 전사 내용",
        source_type="video",
    )
    mock_fetch_video = MagicMock(return_value=mock_doc)
    monkeypatch.setattr(videomod, "fetch_video", mock_fetch_video)

    static_res = FetchStaticResult(None, "", [], {}, None, "https://example.com/api/get-recording?id=123", [], False, {}, doc_type="video")
    monkeypatch.setattr(web, "_fetch_static", lambda _u: static_res)

    doc = web.fetch_web("https://example.com/api/get-recording?id=123")
    assert doc.source_type == "video"
    assert doc.title == "Recorded Video"
    mock_fetch_video.assert_called_once_with("https://example.com/api/get-recording?id=123", full_content=False)



# --- Next.js page data (__NEXT_DATA__) ---

_NEXT_FRAME = "이 사이트의 평가 제도와 신고 절차를 설명하는 안내문입니다. " * 12


def _next_page(page_props: dict, *, dom_body: str = "") -> str:
    import json

    data = json.dumps({"props": {"pageProps": page_props}, "page": "/review/[id]"}, ensure_ascii=False).replace("<", "\\u003c")
    return (
        '<html><head><title>사이트 : 리뷰</title><meta property="og:title" content="빈의 건축 이야기"/></head>'
        f'<body><div id="__next"><section class="pop-wrap">{_NEXT_FRAME}</section>{dom_body}</div>'
        f'<script id="__NEXT_DATA__" type="application/json">{data}</script></body></html>'
    )


def _static_only(monkeypatch, html: str) -> None:
    """The web chain with the HTTP response ``html`` and no later step: only the static step can give the text."""
    from types import SimpleNamespace

    from claire.ingest.registry import registry

    response = SimpleNamespace(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, content=html.encode(), text=html, url="https://news.example.com/review/1")
    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient.get", lambda self, url, **kwargs: response)
    monkeypatch.setattr(web, "_fetch_scrapling", lambda url: (None, "", [], {}, []))
    monkeypatch.setattr(web, "_fetch_cdp", lambda url: (None, "", [], {}, []))
    monkeypatch.setattr(registry, "_core", [])
    monkeypatch.setattr(registry, "_plugin_entries_fn", lambda: [])


def test_fetch_web_reads_body_from_next_data(monkeypatch):
    """A Next.js page that has the article only in __NEXT_DATA__: the static step gives the article, its image, and its link."""
    article = "<p>" + "오토 바그너는 빈 분리파의 스승이다. " * 30 + '</p><img src="https://img.example.com/photo/wagner.jpg" width="1200" height="800"/><p><a href="https://museum.example.org/wagner">박물관</a> 끝 문장.</p>'
    other = "<p>" + "다른 기사의 본문은 이 페이지의 본문이 아니다. " * 40 + "</p>"
    html = _next_page({
        "data": {"review": {"id": 1, "title": "빈의 건축 이야기", "contents": article}},
        "related": [{"title": "다른 기사", "contents": other}],
    })
    _static_only(monkeypatch, html)

    doc = web.fetch_web("https://news.example.com/review/1", full_content=True)

    assert doc.meta["fetch_via"] == "static"
    assert doc.title == "빈의 건축 이야기"
    assert doc.raw_text.startswith("오토 바그너는 빈 분리파의 스승이다.")
    assert "끝 문장." in doc.raw_text
    assert "다른 기사의 본문" not in doc.raw_text
    assert "https://museum.example.org/wagner" in doc.meta["links"]
    assert "https://img.example.com/photo/wagner.jpg" in [image["url"] for image in doc.meta["images"]]


def test_fetch_web_keeps_dom_body_of_next_page(monkeypatch):
    """A Next.js page that also has the article in the server HTML: the page data adds nothing."""
    sentence = "오토 바그너는 빈 분리파의 스승이다. "
    html = _next_page(
        {"data": {"review": {"id": 1, "title": "빈의 건축 이야기", "contents": "<p>" + sentence * 30 + "</p>"}}},
        dom_body="<article><p>" + sentence * 30 + "</p></article>",
    )
    _static_only(monkeypatch, html)

    doc = web.fetch_web("https://news.example.com/review/1", full_content=True)

    assert doc.raw_text.count(sentence.strip()) == 30
